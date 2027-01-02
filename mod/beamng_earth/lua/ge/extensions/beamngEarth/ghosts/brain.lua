-- Earth traffic. Drivers occupy a position along a directed link. Distances
-- stay in road coordinates as Earth swaps snapshots and shifts the origin.
local roads = require('beamngEarth/ghosts/roads')
local curves = require('beamngEarth/ghosts/curves')
local fleet = require('beamngEarth/ghosts/fleet')
local lamps = require('beamngEarth/ghosts/lamps')
local M = {ghosts={}, cfgs={}, time=0, night=false, parkShape=fleet.parkShape}
local min,max,abs,sqrt = math.min,math.max,math.abs,math.sqrt
local candidates, centre, detail = {},nil,{}
local rankAt,renderTick=0,0
local nextId,groundBudget,decisionTime,wheelCount = 0,0,0,0

local function enter(g,link,distance,lane,rebuild)
  g.e,g.s,g.lane=link,distance,min(lane,#link.lanes)
  -- Short streamed links must not hide a sharp corner until the last few
  -- metres. Extend a driver's chosen route once, then consume it in order.
  local path=g.path or {}
  if rebuild then
    local previous=path
    path={}
    local e=link
    for _,old in ipairs(previous) do
      e=e.finish.to[old.b]
      if not e then break end
      path[#path+1]=e
    end
  elseif #path>0 then
    table.remove(path,1)
  end
  local distanceAhead,from,li=0,link,g.lane
  local preview={}
  for i=1,14 do
    local to=path[i] or roads.route(from)
    if not to then break end
    path[i]=to
    local arc=curves.plan(from,to,li)
    if i>1 and arc then
      preview[#preview+1]={arc=arc,at=distanceAhead+arc.start}
    end
    if i>1 then distanceAhead=distanceAhead+from.len end
    if distanceAhead>100 then break end
    from,li=to,min(li,#to.lanes)
  end
  g.path,g.turn,g.preview=path,path[1],preview
  g.arc=curves.plan(link,g.turn,g.lane)
  g.outArc,g.lat,g.stopAt=nil,nil,nil
  g.waited,g.released,g.deadEnd,g.blink=nil,nil,nil,nil
  if g.turn then
    local cross=link.dx*g.turn.dy-link.dy*g.turn.dx
    if abs(cross)>.5 then g.blink=cross>0 and 'left' or 'right' end
  end
end

local function vectors(g)
  local forward=vec3(g.hx,g.hy,g.pitch):normalized()
  return forward,vec3(g.hy,-g.hx,g.bank):cross(forward):normalized()
end

function M.frame(g)
  local forward,up=vectors(g)
  local offset=g.c.mount
  local p=vec3(g.x,g.y,g.z)
  if offset then
    p=p+forward*offset.y+forward:cross(up)*offset.x+up*offset.z
  else
    p=p+up*.45
  end
  return p,forward,up
end

function M.invalidateGround()
  for _,car in ipairs(M.ghosts) do car.probe=0 end
end

-- Refine the navgraph height only where a matching collision surface exists.
-- Reject other bridge decks. Spread probes across frames.
local function surface(g,x,y,z)
  if groundBudget>0 and M.time>=g.probe then
    groundBudget=groundBudget-1
    g.probe=M.time+.12+.09*math.random()
    local h=be:getSurfaceHeightBelow(vec3(x,y,z+1))
    g.lift=h and abs(h-z)<.85 and h-z or 0
  end
  return z+g.lift
end

function M.place(g,dt,snap,camera,forward)
  local e=g.e
  local offset=roads.laneLat(e,g.s,g.lane)
  local x,y,z,tx,ty=curves.position(g)
  -- Blend lane centres across kinks and allow a curb departure to merge.
  local ease=snap and 1 or 1-math.exp(-dt*(g.leaving and 1.4 or 9))
  if not g.lat then g.lat=offset end
  if not snap then g.lat=g.lat+(offset-g.lat)*ease end
  x,y=x+e.dy*(g.lat-offset),y-e.dx*(g.lat-offset)
  z=surface(g,x,y,z)
  if not snap then
    -- Only reconcile a displaced physical return. Normal lane motion has
    -- already been integrated by arc length and needs no second translation.
    if g.rejoin then
      local keep=math.exp(-dt*7)
      x,y=x+g.rejoin.x*keep,y+g.rejoin.y*keep
      g.rejoin.x,g.rejoin.y=g.rejoin.x*keep,g.rejoin.y*keep
      if abs(g.rejoin.x)+abs(g.rejoin.y)<.01 then g.rejoin=nil end
    end
    z=g.z+(z-g.z)*ease
    -- Very short inside turns can imply an impossibly small radius.
    -- Bound steering per metre as well as per second. No pivot at rest.
    local angle=math.atan2(g.hx*ty-g.hy*tx,g.hx*tx+g.hy*ty)
    local limit=min(1.45,g.v/3.5)*dt
    local yaw=max(-limit,min(limit,angle*(1-math.exp(-dt*18))))
    local sin,cos=math.sin(yaw),math.cos(yaw)
    tx,ty=g.hx*cos-g.hy*sin,g.hx*sin+g.hy*cos
    g.yawRate=yaw/max(.001,dt)
  end
  local mag=max(.001,sqrt(tx*tx+ty*ty))
  g.x,g.y,g.z=x,y,z
  g.hx,g.hy,g.pitch=tx/mag,ty/mag,g.pitch+(e.dz-g.pitch)*ease
  -- Never thin visible traffic by distance. Only stagger writes for cars
  -- well behind the camera, and refresh them as soon as the camera turns.
  if camera then
    if forward and (x-camera.x)*forward.x+(y-camera.y)*forward.y < -80
        and (renderTick+g.id)%3~=0 then return end
    if g.v==0 and g.drawX==x and g.drawY==y and g.drawZ==z and
        g.drawHX==g.hx and g.drawHY==g.hy and g.drawPitch==g.pitch then return end
  end
  local f,u=vectors(g)
  fleet.orient(g.obj,x,y,z,f,u)
  g.drawX,g.drawY,g.drawZ,g.drawHX,g.drawHY,g.drawPitch=x,y,z,g.hx,g.hy,g.pitch
end

function M.resumePose(g,p,f,u)
  local m=g.c.mount
  if m then p=p-f*m.y-f:cross(u)*m.x-u*m.z end
  local h=max(.001,sqrt(f.x*f.x+f.y*f.y))
  local x,y=curves.position(g)
  g.drawX=nil
  g.rejoin={x=p.x-x,y=p.y-y}
  g.lat=nil
  g.x,g.y,g.z,g.hx,g.hy,g.pitch=p.x,p.y,p.z,f.x/h,f.y/h,f.z/h
  fleet.orient(g.obj,p.x,p.y,p.z,f,u)
end

function M.spawnGhost(c,link,s,lane,v,paints)
  local body=table.remove(c.pool)
  if not body then return end
  nextId=nextId+1
  local temperament=math.random()
  local g={id=nextId,c=c,obj=body,v=v,odo=0,pitch=link.dz,bank=0,lift=0,probe=0,
    paints=fleet.paint(body,paints),a=0,pace=.83+.20*temperament,
    headway=1.9-.65*temperament,aggression=.23+.15*temperament,
    reaction=.72-.43*temperament,driveAccel=1.55+.85*temperament}
  enter(g,link,s,lane)
  M.ghosts[#M.ghosts+1]=g
  M.place(g,0,true)
  return g
end

function M.removeGhost(i,gone)
  local g=table.remove(M.ghosts,i)
  -- A car can be promoted between detail updates. Drop its reference
  -- immediately so an axle or lamp cannot follow a pooled body.
  if g.detailed then
    for j=1,#detail do
      if detail[j]==g then table.remove(detail,j) break end
    end
    g.detailed=nil
  end
  fleet.detach(g,gone)
  if not gone then g.obj:setHidden(true) end
  local pool=g.c.pool
  pool[#pool+1]=g.obj
  if g.e.finish.owner==g then g.e.finish.owner=nil end
end

function M.recycle(gone)
  for i=#M.ghosts,1,-1 do M.removeGhost(i,gone) end
  candidates,centre,detail,decisionTime,wheelCount,rankAt={},nil,{},0,0,0
  fleet.trim(0,gone)
end

function M.destroyObjects(gone)
  M.recycle(gone)
  fleet.release(M.cfgs,gone)
  if not gone then
    for _,cfg in ipairs(M.cfgs) do
      for _,obj in ipairs(cfg.pool) do obj:delete() end
    end
  end
  M.cfgs={}
end

function M.swapGraph(net)
  roads.install(net)
  if not roads.ready then
    M.recycle()
    return 0
  end
  candidates,centre,detail,decisionTime,rankAt={},nil,{},0,0
  for i=#M.ghosts,1,-1 do
    local g=M.ghosts[i]
    local start=roads.nodes[g.e.a]
    local link=start and start.to[g.e.b]
    if link then
      local old=g.outArc
      local released,waited=g.released,g.waited
      enter(g,link,g.s/g.e.len*link.len,g.lane,true)
      g.released,g.waited=released,waited
      if old then
        local origin=roads.nodes[old.from]
        local incoming=origin and origin.to[link.a]
        if incoming then
          local curve=curves.plan(incoming,link,min(old.lane,#incoming.lanes))
          if curve and g.s<curve.exit then g.outArc=curve end
        end
      end
      g.probe,g.lift=0,0
      M.place(g,0,true)
    else
      M.removeGhost(i)
    end
  end
  return #M.ghosts
end

local function vacancy(x,y,z,list)
  for _,o in ipairs(list) do
    if abs(o.z-z)<3 and (o.x-x)^2+(o.y-y)^2<9^2 then return false end
  end
  return true
end

local function choose()
  local winner,highest
  for _,cfg in ipairs(M.cfgs) do
    local idle=#cfg.pool-cfg.reserved
    local deficit=cfg.quota-cfg.objs+idle
    if idle>0 and deficit>0 and (not winner or deficit>highest) then
      winner,highest=cfg,deficit
    end
  end
  return winner
end

function M.populate(p,cam,target,inner,radius,budget,initial,vehicles)
  if not centre or (p.x-centre.x)^2+(p.y-centre.y)^2>40^2 or centre.r~=radius then
    centre={x=p.x,y=p.y,r=radius}
    candidates=roads.edgesNear(p.x,p.y,radius+40)
  end
  local added=0
  if #candidates==0 then return 0 end
  for _=1,12*budget do
    if #M.ghosts>=target or added>=budget then break end
    local e=candidates[math.random(#candidates)]
    local lane=math.random(#e.lanes)
    local s=e.len*(.14+.72*math.random())
    local x,y,z=roads.point(e,s,e.lanes[lane])
    local d=(p.x-x)^2+(p.y-y)^2
    local inSight=(x-p.x)*cam.fwd.x+(y-p.y)*cam.fwd.y>sqrt(d)*cam.cosHalf
    if e.len>=6 and d>=inner^2 and d<=radius^2 and abs(z-p.z)<80 and
      (initial or not inSight or d>(radius*.62)^2) and
      vacancy(x,y,z,vehicles) and vacancy(x,y,z,M.ghosts) then
      local c=choose()
      if not c then break end
      local g=M.spawnGhost(c,e,s,lane,e.speed*.78)
      if g.arc then
        g.v=min(g.v,sqrt(g.arc.speed^2+4*max(0,g.arc.start-s)))
      end
      if g.turn then added=added+1 else M.removeGhost(#M.ghosts) end
    end
  end
  return added
end

-- Hold an approach at red, or briefly at a stop sign. A yellow is a stop
-- only when a normal deceleration will still stop short of the line.
local function held(g,remaining)
  local e=g.e
  local row=M.signals and M.signals[e.a]
  local signal=row and row[e.b] and row[e.b][1]
  if M.signals and e.via then       -- (a road the map has in pieces, split at a US stop: the signal is on one of them)
    for i=#e.via-1,1,-1 do
      row=M.signals[e.via[i]]
      signal=signal or (row and row[e.via[i+1]] and row[e.via[i+1]][1])
    end
  end
  local action=signal and signal.action or (e.stop and 3 or 0)
  if action==2 then return true end
  if action==1 then return remaining>g.v*g.v/7+2 or g.v<1 end
  if action==3 and not g.released then
    if remaining<4.8 and g.v<.1 then
      g.waited=g.waited or M.time
      g.released=M.time-g.waited>=.85
    else g.waited=nil end
    return not g.released
  end
  return false
end

local function desired(g,vehicles)
  local e=g.e
  local remaining=e.len-g.s
  local speed=e.speed*g.pace*(e.rough and .75 or 1)
  local cause='free'
  local emergency=false
  g.stopAt=nil
  local function cap(v,why)
    if v<speed then speed,cause=v,why end
  end
  local function follow(dist,v)
    if dist<=0 then return end
    local gap=max(0,dist-g.c.info.length-1.8)
    local closing=g.v-v
    if closing>1 and closing^2>9*gap then emergency=true end
    if v<.25 then
      g.stopAt=min(g.stopAt or math.huge,g.s+gap)
    end
    cap(max(0,min(sqrt(v*v+6*gap),v+(gap-g.v*g.headway)*.6)),'following')
  end
  local function queue(link,lane,origin)
    local other=link.first
    while other do
      if other~=g and other.lane==lane then follow(origin+other.s,other.v) end
      other=other.behind
    end
  end
  queue(e,g.lane,-g.s)
  -- Plan braking before the entry tangent. Keep the lateral-acceleration
  -- budget until the back half of the curve is complete.
  local function approach(curve,dist)
    if not curve then return end
    local corner=curve.speed*(.93+.07*g.pace)
    cap(sqrt(corner^2+4.2*max(0,dist-.85*g.v)),'bend')
  end
  approach(g.outArc,0)
  if g.arc then approach(g.arc,g.arc.start-g.s) end
  if g.turn then
    queue(g.turn,min(g.lane,#g.turn.lanes),remaining)
    for _,p in ipairs(g.preview) do approach(p.arc,remaining+p.at) end
    cap(sqrt((g.turn.speed*g.pace)^2+4.2*max(0,remaining-.65*g.v)),'limit')
    -- Two lanes converging on one exit share a queue. At equal progress
    -- give the continuing lane precedence.
    if #e.lanes>#g.turn.lanes then
      local other=e.first
      while other do
        if other.turn==g.turn and other.lane~=g.lane and
            min(other.lane,#g.turn.lanes)==min(g.lane,#g.turn.lanes) then
          local gap=other.s-g.s
          if gap>.5 or (abs(gap)<=.5 and other.lane<g.lane) then
            follow(max(.1,gap)+max(0,remaining-10)*.6,other.v)
          end
        end
        other=other.behind
      end
    end
  else
    cap(sqrt(6*max(0,remaining-2)),'end')
    if remaining<3 and g.v<1 then g.deadEnd=true end
  end
  local node=e.finish
  local stopLine=max(4.5,g.arc and g.arc.entry or 0)
  local committed=g.arc and g.s>g.arc.start+.05
  local mustStop=not committed and held(g,remaining-stopLine+4.5)
  -- A two-way bend has only two neighbours. It does not need a
  -- reservation, even though the graph lists two directed exits.
  local junction=#node.exits>2 or (node.incoming or 0)>2 or
    ((node.incoming or 0)>1 and not node.to[e.a])
  if junction and not committed and remaining<stopLine+max(12,g.v*2.5) then
    if node.owner and (node.expiry<M.time or (node.owner==g and mustStop)) then node.owner=nil end
    if not node.owner and not mustStop then
      node.owner,node.approach=g,e
      node.expiry=M.time+max(1.3,(remaining-stopLine)/max(g.v,3)+1)
    elseif node.owner and node.approach~=e then mustStop=true end
  end
  if mustStop then
    local distance=max(0,remaining-stopLine)
    g.stopAt=min(g.stopAt or math.huge,g.s+distance)
    cap(sqrt(4.6*max(0,distance-.65*g.v)),'junction')
  end
  for _,v in ipairs(vehicles) do
    local dx,dy=v.x-g.x,v.y-g.y
    local along=dx*g.hx+dy*g.hy
    local lateral=dx*g.hy-dy*g.hx
    local vx,vy=v.vx or 0,v.vy or 0
    local crossing=abs(lateral)<4 and abs(lateral+.45*(vx*g.hy-vy*g.hx))<1.85
    if along>0 and along<90 and (abs(lateral)<2.1 or crossing) and abs(v.z-g.z-g.pitch*along)<2.6 then
      -- Beyond a bend the straight-ahead projection is no longer our lane.
      local sight=g.arc and g.arc.speed<e.speed*.9 and max(8,g.arc.start-g.s+5) or 90
      if along<sight then follow(along,max(0,vx*g.hx+vy*g.hy)) end
    end
  end
  if speed<.25 and g.v<.5 then g.wake=M.time+g.reaction end
  if g.wake and M.time<g.wake then speed=0 end
  g.cause,g.emergency=cause,emergency
  if emergency then return -7.5 end
  return max(-4.6,min(g.driveAccel,(speed-g.v)*1.8))
end

function M.decisionDue(dt)
  return M.time+dt>=decisionTime
end

-- Keep only the nearest K cars (at most 16). No full population sort or
-- temporary candidate records. Resolve equal distances by stable spawn id.
local function consider(g,d2,k)
  local n=#detail
  if n==k and d2>=detail[n].range and
      (d2>detail[n].range or g.id>detail[n].id) then return end
  if n==k then detail[n].detailed=nil end
  local j=min(n+1,k)
  while j>1 do
    local previous=detail[j-1]
    if previous.range<d2 or (previous.range==d2 and previous.id<g.id) then break end
    detail[j]=previous
    j=j-1
  end
  detail[j],g.range,g.detailed=g,d2,true
end

function M.update(dt,focus,cam,opts,vehicles,room)
  local work=room~=false
  M.time=M.time+dt
  groundBudget=work and 14 or 0
  if M.time>=decisionTime then
    decisionTime=M.time+.10
    -- Link-local queues avoid an all-pairs driver scan.
    for _,g in ipairs(M.ghosts) do
      g.behind,g.e.first=g.e.first,g
    end
    for _,g in ipairs(M.ghosts) do g.command=desired(g,vehicles) end
    for _,g in ipairs(M.ghosts) do g.e.first,g.behind=nil,nil end
  end
  renderTick=renderTick+1
  local beams=M.night and opts.beams or 0
  local k=min(16,max(opts.wheels,beams))
  local rank=work and k>0 and M.time>=rankAt
  if rank or k==0 then
    for j=#detail,1,-1 do detail[j].detailed,detail[j]=nil,nil end
    rankAt=rank and M.time+.10 or 0
  end
  local camera=cam.pos
  for i=#M.ghosts,1,-1 do
    local g=M.ghosts[i]
    local diff=(g.command or 0)-g.a
    if g.emergency then g.a=-7.5
    else g.a=g.a+max(-7*dt,min(5*dt,diff)) end
    local speed=max(0,g.v+dt*g.a)
    if speed==0 then g.a=0 end
    local advance=(speed+g.v)*dt*.5
    if g.stopAt and g.stopAt<=g.e.len and (g.s+advance>=g.stopAt or (speed<.4 and g.stopAt-g.s<.14)) then
      advance,speed,g.a=min(advance,max(0,g.stopAt-g.s)),0,0
    end
    g.v,g.odo=speed,g.odo+advance
    curves.advance(g,advance,enter)
    if g.leaving and g.leaving<=M.time then g.leaving,g.blink=nil,nil end
    if g.s>=g.e.len or g.deadEnd or (g.x-focus.x)^2+(g.y-focus.y)^2>(opts.radius+25)^2 then
      M.removeGhost(i)
    else
      M.place(g,dt,false,camera,cam.fwd)
      if rank then
        local d2=(g.x-camera.x)^2+(g.y-camera.y)^2+(g.z-camera.z)^2
        if d2<145^2 then consider(g,d2,k) end
      end
    end
  end
  local count=min(#detail,opts.wheels,wheelCount+(work and 1 or 0))
  for i=1,count do
    local f,u=vectors(detail[i])
    fleet.wheels(detail[i],i,f,u,work)
  end
  fleet.trim(count,false)
  wheelCount=count
  lamps.update(detail,beams,work)
end
return M
