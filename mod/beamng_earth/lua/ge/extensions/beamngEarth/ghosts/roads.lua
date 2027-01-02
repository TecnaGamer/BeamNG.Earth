-- Directed lane geometry over an immutable Earth navgraph snapshot. All distances in metres.
local M = {edges = {}, nodes = {}, cells = {}}
local size = 64
local floor, sqrt, min, max = math.floor, math.sqrt, math.min, math.max

local function index(grid, edge, x, y)
  local col = grid[x] or {}
  grid[x] = col
  local bucket = col[y] or {}
  col[y] = bucket
  if bucket[#bucket] ~= edge then bucket[#bucket+1] = edge end
end

local function connect(net, row, reverse)
  local count = row[reverse and 5 or 4] or 0
  if count < 1 or (reverse and row[3] == 1) then return end
  local a, b = row[reverse and 2 or 1], row[reverse and 1 or 2]
  local start, finish = net.nodes[a], net.nodes[b]
  if not start or not finish or start == finish or start.to[b] then return end
  local x, y, z = finish.x-start.x, finish.y-start.y, finish.z-start.z
  local run = sqrt(x*x+y*y)
  if run < 0.5 then return end
  local total = count + (row[3] == 1 and 0 or (row[reverse and 4 or 5] or 0))
  local r1, r2 = row[8] or start.r, row[9] or row[8] or finish.r
  if reverse then r1, r2 = r2, r1 end
  local lanes = {}
  for i=1,count do
    -- Outer lane first, reversing the cross section for left-side travel.
    lanes[i] = (net.left and -1 or 1) * (1 - (2*i-1)/total)
  end
  local link = {a=a, b=b, start=start, finish=finish, lanes=lanes, dx=x/run, dy=y/run,
    dz=z/run, len=sqrt(run*run+z*z), run=run, speed=max(3,min(row[6] or 12,39)),
    width=r1, taper=r2-r1, rough=row[11]==true}
  if row.via then
    link.via = {}
    for i, id in ipairs(row.via) do link.via[reverse and #row.via+1-i or i] = id end
  end
  start.to[b] = link
  finish.incoming=(finish.incoming or 0)+1
  start.exits[#start.exits+1] = link
  net.edges[#net.edges+1] = link
  local steps = math.ceil(run/(size/2))
  for j=0,steps do
    index(net.cells,link,floor((start.x+x*j/steps)/size),floor((start.y+y*j/steps)/size))
  end
end

-- The graph's edges with the roads split at a US stop point (graph.stopNodes) in one piece again: a ghost looks for a
-- stop on the link it is on, and the piece past the stop point is too short to brake on. Such a row keeps its nodes
-- (via): the game's map has the pieces, and its signals hang on those.
function M.whole(graph)
  local split = graph.stopNodes
  if not split or not next(split) then return graph.edges end
  local rows, at = {}, {}
  for _, row in ipairs(graph.edges) do
    if split[row[1]] or split[row[2]] then
      for i=1,2 do
        if split[row[i]] then
          at[row[i]] = at[row[i]] or {}
          at[row[i]][i] = row          -- ([1]: the piece that leaves the node, [2]: the one that ends there)
        end
      end
    else
      rows[#rows+1] = row
    end
  end
  for _, row in ipairs(graph.edges) do
    if split[row[2]] and not split[row[1]] then       -- (the first piece: on through its nodes to the last one)
      local last, via = row, { row[1], row[2] }
      while last and split[last[2]] do
        last = at[last[2]][1]
        if last then via[#via+1] = last[2] end
      end
      if last then
        local one = {}
        for i=1,12 do one[i] = row[i] end
        one[2] = last[2]
        if last[9] ~= nil then one[9] = last[9] end
        one.via = via
        rows[#rows+1] = one
      end
    end
  end
  return rows
end

function M.build(graph, nav, step)
  local net = {source=graph, left=(graph.rules or nav.rules or {}).rightHandDrive==true,
    edges={}, nodes={}, cells={}}
  local split = graph.stopNodes or {}
  for id, p in pairs(graph.nodes) do
    if not split[id] then net.nodes[id] = {x=p[1], y=p[2], z=p[3], r=p[4] or 3, exits={}, to={}} end
    step()
  end
  for _, row in ipairs(M.whole(graph)) do
    local a, b = graph.nodes[row[1]], graph.nodes[row[2]]
    if a and b and (row[7] or 1)>0 and not nav.tooSteep(a,b) then
      connect(net,row,false)
      connect(net,row,true)
    end
    step()
  end
  for _, junction in ipairs(graph.signals or {}) do
    for _, approach in ipairs(junction.app or {}) do
      local from = net.nodes[approach[1]]
      local link = from and from.to[junction.j]
      if link then link.stop = junction.kind ~= 'signal' end
    end
    step()
  end
  for _, ends in pairs(split) do
    local from = net.nodes[ends[1]]
    local link = from and from.to[ends[2]]
    if link then
      link.stop = true
      from = net.nodes[ends[3]]                -- (the stop lies before a bend: not a second one on the short piece after it)
      link = from and from.to[ends[4]]
      if link then link.stop = nil end
    end
  end
  return net
end

function M.install(net)
  net = net or {nodes={}, edges={}, cells={}}
  M.nodes, M.edges, M.cells = net.nodes, net.edges, net.cells
  M.left, M.source, M.ready = net.left, net.source, #net.edges>0
end

function M.edgesNear(x,y,radius)
  local found, seen = {}, {}
  local r = radius+size/2
  for i=floor((x-r)/size),floor((x+r)/size) do
    local col = M.cells[i]
    if col then
      for j=floor((y-r)/size),floor((y+r)/size) do
        local group = col[j]
        if group then
          for _, link in ipairs(group) do
            if not seen[link] then
              seen[link] = true
              found[#found+1] = link
            end
          end
        end
      end
    end
  end
  return found
end

function M.laneLat(link,s,lane)
  return (link.width + link.taper*s/link.len)*link.lanes[lane]
end

function M.point(link,s,fraction)
  local side = fraction*(link.width + link.taper*s/link.len)
  local d = s*link.run/link.len
  return link.start.x + link.dx*d + link.dy*side, link.start.y + link.dy*d - link.dx*side,
    link.start.z + link.dz*d
end

-- Select once on entering a link. Prefer continuing along a through road.
function M.route(link)
  local best, score
  for _, option in ipairs(link.finish.exits) do
    local alignment = option.dx*link.dx + option.dy*link.dy
    if option.b~=link.a and alignment > -0.87 then
      local cost = -math.log(max(1e-6,math.random()))/(1+4*max(0,alignment)^2)
      if not best or cost<score then best,score=option,cost end
    end
  end
  return best
end
return M
