-- The launcher prepares the player's stock meshes outside the distributed
-- mod. Only constant paths are accepted from the optional local manifest.
local M = {nativeCount=0}
local dir = '/levels/beamng_earth/art/shapes/beamngEarth/ambient/'
local stock = '/temp/beamngEarth/shapes/ambient_stock/'
local agent = '/temp/beamngEarth/shapes/ambient_agent/'
local families = {agent_traffic_eu2=true, agent_traffic_eunew1=true, agent_traffic_jp2=true}
local styles = {
  {'sunburst2_sedan_base','sedan',4.8,1.84,.32},
  {'vivace_base','compact',4.1,1.76,.30},
  {'roamer_base','utility',4.94,1.96,.38},
  {'etk800_base_wagon','wagon',4.72,1.83,.32},
  {'van_delivery','van',5.42,2.02,.36},
  {'bastion_base','sedan',4.8,1.84,.32},
  {'covet_base','compact',4.1,1.76,.30},
  {'sunburst2_wagon_base','wagon',4.72,1.83,.32}
}
local shades = {{.78,.82,.85},{.27,.31,.35},{.12,.14,.16},{.47,.53,.6},
                {.68,.15,.10},{.19,.33,.49},{.76,.74,.67},{.27,.39,.35}}
local function color()
  local t = shades[math.random(#shades)]
  local p = {baseColor={t[1],t[2],t[3],1}, metallic=.32, roughness=.48, clearcoat=.65, clearcoatRoughness=.18}
  return {p,p,p}
end

local function valid(info,key,base)
  if type(info)~='table' or type(info.length)~='number' or type(info.width)~='number'
      or not (info.length>3 and info.length<7 and info.width>1 and info.width<3) then return false end
  for _,endName in ipairs({'F','R'}) do
    local axle=info[endName]
    if type(axle)~='table' or type(axle[1])~='number' or type(axle[2])~='number'
        or not (math.abs(axle[1])<3 and axle[2]>.2 and axle[2]<.55) then return false end
  end
  for _,part in ipairs({'','_body','_F','_R'}) do
    if not FS:fileExists(base..key..part..'.cdae') then return false end
  end
  return true
end

local function agentCars(list)
  if not jsonReadFile or not FS:fileExists(agent..'fleet.json') then return end
  local ok,file=pcall(jsonReadFile,agent..'fleet.json')
  if not ok or type(file)~='table' or file.recipe~=1 or type(file.cars)~='table' then return end
  local loaded,keys={},{}
  local function load(path)
    if loaded[path]==nil then
      if not FS:fileExists(path) then return false end
      local success,result=pcall(loadJsonMaterialsFile,path)
      loaded[path]=success and result~=false
    end
    return loaded[path]
  end
  for key in pairs(file.cars) do
    if type(key)=='string' and #key<64 and key:match('^[a-z0-9]+_[a-z0-9_]+$') then
      keys[#keys+1]=key
    end
  end
  table.sort(keys)
  for _,key in ipairs(keys) do
    local info=file.cars[key]
    if valid(info,key,agent) and families[info.model] then
      local root='/vehicles/'..info.model..'/'
      local path=root..key..'.pc'
      local extra=root..key:match('^([^_]+)')..'.materials.json'
      -- A previous cache cannot activate a disabled or removed mod.
      if FS:fileExists(path) and load(root..'main.materials.json')
          and (not FS:fileExists(extra) or load(extra)) then
        load(root..'lights.materials.json')
        list[#list+1]={key=key, model=info.model, config=path:sub(2), native=agent..key,
          style=agent..key..'.cdae', info=info, pool={}, objs=0, reserved=0, details={}}
      end
    end
  end
end

function M.prepare(list,source)
  loadJsonMaterialsFile(dir..'main.materials.json')
  local agents={}
  if source=='agent' or source=='mixed' then agentCars(agents) end
  -- With fewer physical slots than models, vary the selection on each
  -- new fleet. Keep that order stable through ordinary settings reloads.
  for i=#agents,2,-1 do
    local j=math.random(i)
    agents[i],agents[j]=agents[j],agents[i]
  end
  M.agentCount=#agents
  M.nativeCount=#agents
  if source=='agent' and #agents>0 then
    for _,cfg in ipairs(agents) do list[#list+1]=cfg end
    return true
  end
  local definitions,loaded={},{}
  if jsonReadFile and FS:fileExists(stock..'fleet.json') then
    local ok,file=pcall(jsonReadFile,stock..'fleet.json')
    if ok and type(file)=='table' and file.recipe==2 and type(file.cars)=='table' then
      definitions=file.cars
    end
  end
  local function materials(family)
    if loaded[family] then return true end
    local path='/vehicles/simple_traffic/'..family..'.materials.json'
    if not FS:fileExists(path) then return false end
    local ok,result=pcall(loadJsonMaterialsFile,path)
    loaded[family]=ok and result~=false
    return loaded[family]
  end
  for _, spec in ipairs(styles) do
    local path = 'vehicles/simple_traffic/'..spec[1]..'.pc'
    if FS:fileExists(dir..spec[2]..'.dae') and FS:fileExists('/'..path) then
      local cfg = {model='simple_traffic', key=spec[1], config=path, style=dir..spec[2]..'.dae', pool={}, objs=0, reserved=0,
        info={length=spec[3], width=spec[4], tyre=spec[5]}}
      local info=definitions[cfg.key]
      if valid(info,cfg.key,stock) and materials('main') and materials(cfg.key:match('^([^_]+)'))
          and (cfg.key~='roamer_base' or materials('van')) then
        cfg.native=stock..cfg.key
        cfg.style,cfg.info=cfg.native..'.cdae',info
        cfg.details={}
        M.nativeCount=M.nativeCount+1
      end
      list[#list+1]=cfg
    end
  end
  if #agents>0 then
    -- Interleave sources even with a small physical pool. Equalize their
    -- combined shares in visual-only mode with unequal roster sizes.
    local n=#list
    for _,c in ipairs(list) do c.visualShare=#agents end
    for i,c in ipairs(agents) do
      c.visualShare=math.max(n,1)
      table.insert(list,math.min(2*i-1,#list+1),c)
    end
  end
  return #list>0
end

local function mesh(name)
  local obj = createObject('TSStatic')
  obj.canSave = false
  obj.useInstanceRenderData = true
  for k,v in pairs({shapeName=name,dynamic='true',collisionType='None',decalType='None'}) do
    obj:setField(k,0,v)
  end
  obj:registerObject('')
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(obj) end
  obj:setHidden(true)
  return obj
end

local function show(obj,paints)
  local rgb = paints[1].baseColor
  obj:setField('instanceColor',0,string.format('%.3f %.3f %.3f 1',rgb[1],rgb[2],rgb[3]))
  obj:setHidden(false)
end

function M.paint(obj,paints)
  paints = paints or color()
  show(obj,paints)
  return paints
end

-- Weighted round robin, never allocating an unpromotable model when using
-- physics. Reserve space for the ghosts that are currently physical.
local function makeDetail(cfg)
  local set={mesh(cfg.native..'_body.cdae'),mesh(cfg.native..'_F.cdae'),mesh(cfg.native..'_R.cdae')}
  cfg.details[#cfg.details+1]=set
  return set
end

function M.fill(list,limit,physical,wheels)
  for _,c in ipairs(list) do
    c.quota = c.reserved
    c.share = (physical and c.slots or c.visualShare or 1)*(c.weight or 1)
  end
  local remaining = limit
  for _,c in ipairs(list) do remaining=remaining-c.reserved end
  for i=1,remaining do
    local winner
    for _,c in ipairs(list) do
      if c.share>0 and (not winner or (c.quota+1)*winner.share < (winner.quota+1)*c.share) then winner=c end
    end
    if not winner then break end
    winner.quota = winner.quota+1
  end
  local created = 0
  local start = (os.clockhp or os.clock)()
  for _,c in ipairs(list) do
    if c.native and (wheels or 0)>0 and c.quota>0 and #c.details==0 then
      makeDetail(c)
      return false
    end
    while c.objs<c.quota do
      c.pool[#c.pool+1] = mesh(c.style)
      c.objs, created = c.objs+1, created+1
      if created>=4 or (os.clockhp or os.clock)()-start>.001 then return false end
    end
  end
  return true
end

function M.orient(obj,x,y,z,f,u)
  local q = quatFromDir(f,u)
  obj:setPosRot(x,y,z,q.x,q.y,q.z,q.w)
end

function M.parkShape(c,x,y,z,dx,dy,pitch,bank)
  local o = mesh(c.style)
  local forward = vec3(dx,dy,pitch):normalized()
  local up = vec3(dy,-dx,bank):cross(forward):normalized()
  M.orient(o,x,y,z,forward,up)
  return o,M.paint(o)
end

-- Near cars can exchange one complete shape for a body and two rotating
-- axle pairs. Keep the complete mesh for all other cars, including parking.
local leases={}
local function detach(g,gone)
  local set=leases[g]
  if not set then return end
  if not gone then
    for i=1,3 do set[i]:setHidden(true) end
    g.obj:setHidden(false)
  end
  leases[g],set.owner=nil,nil
end
M.detach=detach

local function animate(g,f,u,work)
  local c=g.c
  local set=leases[g]
  if not set then
    for _,candidate in ipairs(c.details) do
      if not candidate.owner then set=candidate break end
    end
    if not set and work==false then return end
    set=set or makeDetail(c)
    leases[g],set.owner=set,g
    g.obj:setHidden(true)
    for i=1,3 do show(set[i],g.paints) end
  end
  set.visible=true
  M.orient(set[1],g.x,g.y,g.z,f,u)
  for i=2,3 do
    local axle=i==2 and c.info.F or c.info.R
    local p=vec3(g.x,g.y,g.z)+f*axle[1]+u*axle[2]
    local t=g.odo/axle[2]
    local a,b=math.cos(t),math.sin(t)
    M.orient(set[i],p.x,p.y,p.z,f*a-u*b,u*a+f*b)
  end
end

function M.release(list,gone)
  for g in pairs(leases) do detach(g,gone) end
  for _,cfg in ipairs(list) do
    if cfg.details then
      if not gone then
        for _,set in ipairs(cfg.details) do
          for i=1,3 do set[i]:delete() end
        end
      end
      cfg.details={}
    end
  end
  M.nativeCount,M.agentCount=0,0
end

-- Silhouette fallback for a missing game installation or unsupported shape.
local rims,usedRims = {},0
function M.wheels(g,slot,f,u,work)
  if g.c.native then return animate(g,f,u,work) end
  if work==false and usedRims+4>#rims then return end
  local right = f:cross(u)
  local size = g.c.info
  local angle = g.odo/size.tyre
  local rotated = f*math.cos(angle) - u*math.sin(angle)
  for i=1,4 do
    usedRims=usedRims+1
    local k=usedRims
    local rim = rims[k] or mesh(dir..'rim.dae')
    rims[k] = rim
    local p = vec3(g.x,g.y,g.z) + f*((i<=2 and 1 or -1)*size.length*.303)
      + right*((i%2==0 and 1 or -1)*(size.width/2+.025)) + u*size.tyre
    M.orient(rim,p.x,p.y,p.z,rotated,right:cross(rotated))
    rim:setHidden(false)
  end
end

function M.trim(count,gone)
  for g,set in pairs(leases) do
    if not set.visible or count==0 then detach(g,gone) else set.visible=false end
  end
  for i=#rims,usedRims+1,-1 do
    if not gone then rims[i]:delete() end
    rims[i]=nil
  end
  usedRims=0
end
return M
