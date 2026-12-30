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
  start.to[b] = link
  finish.incoming=(finish.incoming or 0)+1
  start.exits[#start.exits+1] = link
  net.edges[#net.edges+1] = link
  local steps = math.ceil(run/(size/2))
  for j=0,steps do
    index(net.cells,link,floor((start.x+x*j/steps)/size),floor((start.y+y*j/steps)/size))
  end
end

function M.build(graph, nav, step)
  local net = {source=graph, left=(graph.rules or nav.rules or {}).rightHandDrive==true,
    edges={}, nodes={}, cells={}}
  for id, p in pairs(graph.nodes) do
    net.nodes[id] = {x=p[1], y=p[2], z=p[3], r=p[4] or 3, exits={}, to={}}
    step()
  end
  for _, row in ipairs(graph.edges) do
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
