-- Lease matching vehicles only for the cars immediately around the player.
-- The visual pool reserves each promoted car's shape for the return trip.
local M = { promoted = 0, demoted = 0, taken = 0, loads = 0, reuses = 0, recycled = 0 }
local brain = require('beamngEarth/ghosts/brain')
local roads = require('beamngEarth/ghosts/roads')
local players = require('beamngEarth/localplayers')
local sqrt, abs, max, min = math.sqrt, math.abs, math.max, math.min
local cars, occupied = {}, {}
-- One short observation per moving handoff. No continuous speed controller.
local checks={}
local roll={checked=0, lost=0, corrected=0, confirmed=0, lastTarget=0, lastForward=0}
M.roll=roll
local clock, nextPass, nextSpawn, nextWarning, serial = 0, 0, 0, 0, 0
local stoppedFor, preloadWaiting = 0, false
local function clear(t) for key in pairs(t) do t[key]=nil end end
local available,loaded,donors,demand,failedUntil={},{},{},{},{}
local field = 'beamngEarthAmbientOwner'
local function warn(s)
  if clock >= nextWarning then
    log('W', 'beamngEarth.ghosttraffic', tostring(s))
    nextWarning = clock + 10
  end
end

function M.kind(id)
  local c = cars[id]
  if c then return c.active and 'traffic' or 'parked' end
end

local function unreserve(c)
  checks[c.id]=nil
  if c.active then c.cfg.reserved = max(0, (c.cfg.reserved or 0) - 1) end
  c.active = false
end

function M.forget(id)
  local c = cars[id]
  if c then unreserve(c) cars[id] = nil end
end

-- ID reuse, user vehicle switches and multiseat all end ownership immediately.
local function owned(c)
  local v = be:getObjectByID(c.id)
  if not v or v:getDynDataFieldbyName(field, 0) ~= c.token or v:getJBeamFilename() ~= (c.cfg.model or 'simple_traffic') then
    M.forget(c.id)
    return
  end
  if players.controlled(c.id, v, occupied) then
    M.forget(c.id)
    v:setDynDataFieldbyName(field, 0, '')
    v.playerUsable = true
    v:queueLuaCommand('ai.setMode("disabled")')
    M.taken = M.taken + 1
    return
  end
  return v
end

function M.take(id)
  if not cars[id] then return end
  occupied[id] = true
  owned(cars[id])
end

local function retire(c)
  local v = owned(c)
  if not v then return end
  M.forget(c.id)
  v:delete()
end

function M.reset(gone)
  if not gone and next(cars) then players.snapshot(occupied) end
  for id,c in pairs(cars) do
    if gone then M.forget(id) else retire(c) end
  end
  nextPass, nextSpawn, stoppedFor, preloadWaiting = 0, 0, 0, false
  clear(available)
  clear(loaded)
  clear(donors)
  clear(demand)
  clear(failedUntil)
end

-- A deformed body must not be teleported into another driver's place.
-- Retire wrecks when parking them. The stopped-only loader can refill later.
local function damaged(c)
  local state=map and map.objects and map.objects[c.id]
  return state and type(state.damage)=='number' and state.damage>500
end

local function park(c,v)
  unreserve(c)
  c.parked=clock
  if damaged(c) then retire(c) return end
  v:queueLuaCommand('ai.setMode("disabled")')
  v:setActive(0)
end

function M.parkAll()
  stoppedFor=0
  if next(cars) then players.snapshot(occupied) end
  for _,c in pairs(cars) do
    local v=owned(c)
    if v and c.active then
      park(c,v)
    end
  end
  nextPass=0
end

function M.count()
  local n, total = 0, 0
  for _,c in pairs(cars) do
    if c.active then n=n+1 end
    total=total+1
  end
  return n, total
end

-- Do not jump between overlapping decks or project a car onto an oncoming lane.
local function match(p, f)
  local best, dist, lane, lat, score = nil, 0, 1, 0, 4.5
  for _,e in ipairs(roads.edgesNear(p.x,p.y,15)) do
    if f.x*e.dx+f.y*e.dy > 0.72 then
      local a = roads.nodes[e.a]
      local x,y = p.x-a.x,p.y-a.y
      local along = x*e.dx+y*e.dy
      local s = along * sqrt(1+e.dz*e.dz)
      local side, height = x*e.dy-y*e.dx, abs(p.z-a.z-along*e.dz)
      if s>=-1 and s<=e.len+1 and height<2.4 then
        s=max(0,min(s,e.len))
        for i=1,#e.lanes do
          local off=abs(side-roads.laneLat(e,s,i))
          local cost=off+height+abs(s-along*sqrt(1+e.dz*e.dz))
          if off<2.1 and cost<score then
            best,dist,lane,lat,score=e,s,i,side,cost
          end
        end
      end
    end
  end
  return best,dist,lane,lat
end
M.match = match

local function demote(c,v,p,d,opts,force)
  local f,up=v:getDirectionVector(),v:getDirectionVectorUp()
  local e,s,li,lat=match(p,f)
  local ghost
  if d<opts.radius*1.12 and e and up.z>0.78 and #c.cfg.pool>0 then
    local safe=true
    for _,g in ipairs(brain.ghosts) do
      if abs(g.z-p.z)<3 and (g.x-p.x)^2+(g.y-p.y)^2<13 then safe=false break end
    end
    if safe then
      local vel=v:getVelocity()
      local speed=max(0,min(60,vel.x*f.x+vel.y*f.y+(vel.z or 0)*(f.z or 0)))
      ghost=brain.spawnGhost(c.cfg,e,s,li,speed,c.paints)
      if ghost then
        ghost.lat,ghost.returned=lat,clock
        if c.driver then
          for k,val in pairs(c.driver) do
            ghost[k]=val
          end
        end
        ghost.v=speed
        ghost.odo=(ghost.odo or 0)+(c.travel or 0)
        if brain.resumePose then brain.resumePose(ghost,p,f,up) else brain.place(ghost,0,true) end
      end
    end
  end
  if not ghost and not force and d<min(opts.radius,opts.promoteDist+75) then return false end
  park(c,v)
  M.demoted=M.demoted+1
  return true
end

local function suitable(g,vehicles,api)
  -- Only the clipped map has paths for the vehicle AI. Its shape can be
  -- slightly different from the server graph after Earth merges short links.
  if not map or not map.findClosestRoad or not map.getMap then return false end
  local m=map.getMap()
  if not m or not m.nodes then return false end
  local a,b=map.findClosestRoad(vec3(g.x,g.y,g.z))
  local A,B=m.nodes[a],m.nodes[b]
  if not A or not B then return false end
  local ex,ey=B.pos.x-A.pos.x,B.pos.y-A.pos.y
  local length=sqrt(ex*ex+ey*ey)
  if length<0.2 or abs(g.hx*ex+g.hy*ey)<length*0.60 then return false end
  local t=max(0,min(1,((g.x-A.pos.x)*ex+(g.y-A.pos.y)*ey)/(length*length)))
  if abs(g.z-(A.pos.z+t*(B.pos.z-A.pos.z)))>2.5 then return false end
  local width=max(A.radius or 3,B.radius or 3)+1
  if (g.x-A.pos.x-t*ex)^2+(g.y-A.pos.y-t*ey)^2>width*width then return false end
  for _,o in ipairs(vehicles) do
    local x,y=o.x-g.x,o.y-g.y
    if abs((o.z or g.z)-g.z)<3 and abs(x*g.hx+y*g.hy)<7 and abs(x*g.hy-y*g.hx)<2.55 then return false end
  end
  if api.collisionReady and api.collisionReady(g.x,g.y,4)==false then return false end
  local z=be:getSurfaceHeightBelow(vec3(g.x,g.y,g.z+1))
  return z and abs(z-g.z)<0.70
end

-- Warm inactive slots independently of how many roads or cars are nearby.
-- Give every model a slot before adding duplicates. Among equally represented
-- models, prefer the ones we can use nearby. This also works on an empty road.
-- Use one roster for both the visual shapes and the physical cars. Keep
-- existing slots through reloads and prefer distinct models before duplicates.
function M.plan(capacity)
  local used=0
  for _,cfg in ipairs(brain.cfgs) do cfg.slots=0 end
  for _,c in pairs(cars) do
    c.release=false
    if used<capacity and c.cfg.slots==0 then
      c.cfg.slots=1
      used=used+1
    else c.release=true end
  end
  for _,c in pairs(cars) do
    if used>=capacity then break end
    if c.release then
      c.release=false
      c.cfg.slots=c.cfg.slots+1
      used=used+1
    end
  end
  for i=used+1,capacity do
    local best,agentSlots,stockSlots=nil,0,0
    for _,cfg in ipairs(brain.cfgs) do
      if cfg.model and cfg.model~='simple_traffic' then agentSlots=agentSlots+cfg.slots
      else stockSlots=stockSlots+cfg.slots end
    end
    local bestCount
    for _,cfg in ipairs(brain.cfgs) do
      -- Balance sources before applying local preferences in a mixed fleet.
      local count=(cfg.model and cfg.model~='simple_traffic') and agentSlots or stockSlots
      if not best or count<bestCount or (count==bestCount and (cfg.slots<best.slots or
          (cfg.slots==best.slots and (cfg.weight or 1)>(best.weight or 1)))) then
        best,bestCount=cfg,count
      end
    end
    if best then best.slots=best.slots+1 end
  end
end

local function chooseModel(focus)
  clear(demand)
  for _,g in ipairs(brain.ghosts) do
    local d2=(g.x-focus.x)^2+(g.y-focus.y)^2
    demand[g.c]=(demand[g.c] or 0)+1/(400+d2)
  end
  local best,copies,score=nil,math.huge,-1
  for _,cfg in ipairs(brain.cfgs) do
    local count,weight=loaded[cfg] or 0,demand[cfg] or 0
    if (not cfg.slots or count<cfg.slots) and (failedUntil[cfg] or 0)<=clock and (count<copies or (count==copies and weight>score)) then
      best,copies,score=cfg,count,weight
    end
  end
  return best
end

-- The only synchronous vehicle load in hybrid traffic. Stage clear of road
-- traffic and switch off in the same callback, before the next physics step.
-- The first activation, like every reuse, must pass the normal road checks.
local function preload(focus,vehicles,total,capacity,api)
  if total>=capacity or not focus.stopped or stoppedFor<1 or clock<nextSpawn or not focus.z then return end
  if not brain.cfgs or not core_vehicles or not core_vehicles.spawnNewVehicle then return end
  local cfg=chooseModel(focus)
  if not cfg then return end
  local z=focus.z+80+total*5
  for _,o in ipairs(vehicles) do
    if o.z and math.abs(o.z-z)<6 and (o.x-focus.x)^2+(o.y-focus.y)^2<100 then return end
  end
  nextSpawn=clock+0.40
  local ok,v=pcall(core_vehicles.spawnNewVehicle,cfg.model or 'simple_traffic',{
    config=cfg.config,pos=vec3(focus.x,focus.y,z),autoEnterVehicle=false,
    safeSpawn=false,cling=false,centeredPosition=false,vehicleName='bne_ambient'
  })
  if not ok or not v then
    failedUntil[cfg]=clock+15
    warn('Could not preload '..cfg.key)
    return
  end
  local id=v:getId()
  serial=serial+1
  local c={id=id,cfg=cfg,token='earth_'..serial..'_'..id,parked=clock,active=false}
  v:setDynDataFieldbyName(field,0,c.token)
  -- Tab passes it by, as the game's own traffic (gameplay/traffic.lua), unless the player allows switching to traffic.
  local game=rawget(_G,'settings')
  v.playerUsable=game and game.getValue and game.getValue('trafficEnableSwitching') and true or false
  cars[id]=c
  if not owned(c) then return end
  -- Calibrate our ground-centred mesh to the installed vehicle's own
  -- reference node. Only sample a fresh, undamaged, upright chassis.
  if v.getSpawnWorldOOBB and v.getDirectionVectorUp then
    local box=v:getSpawnWorldOOBB()
    local f,u=v:getDirectionVector(),v:getDirectionVectorUp()
    if box and u.z>.95 then
      local center=box:getCenter()
      local d=v:getPosition()-vec3(center.x,center.y,center.z)
      local right=f:cross(u)
      local function projection(a) return d.x*a.x+d.y*a.y+d.z*a.z end
      local height=projection(u)+box:getHalfExtents().z
      if height>.05 and height<2 then
        cfg.mount={x=projection(right),y=projection(f),z=height}
      end
    end
  end
  v:setActive(0)
  M.loads=M.loads+1
  if total+1==capacity then
    local msg='Hybrid traffic ready ('..capacity..' physical slots loaded)'
    log('I','beamngEarth.ghosttraffic',msg)
    if api.notify then api.notify(msg,4) end
  elseif total==0 and api.notify then
    api.notify('Loading '..capacity..' traffic vehicles. Stay stopped to finish.',5)
  end
end

local function paint(v,paints)
  local function color(p)
    local a=p.baseColor
    return ColorF(a[1],a[2],a[3],a[4] or 1):asLinear4F()
  end
  v.color,v.colorPalette0,v.colorPalette1=color(paints[1]),color(paints[2]),color(paints[3])
  v:setMetallicPaintData(paints)
end

local function wheelCommand(speed)
  return string.format(' if not beamngEarth_spawnMotion then extensions.load("beamngEarth_spawnMotion") end if beamngEarth_spawnMotion then beamngEarth_spawnMotion.applyRollingSpeed(%.3f) end',speed)
end

-- BeamNG's no-reset placement uses the *relative* cluster orientation.
-- Setting the world transform with setPositionRotation schedules a physics
-- reset, which can clear velocity and AI inputs after the old handoff.
local function placeRolling(v,pos,f,u,speed)
  local node=v:getRefNodeId()
  local q=quatFromDir(f*(-1),u)
  local current=quat(v:getClusterRotationSlow(node))
  local delta=current:inversed()*q
  v:setClusterPosRelRot(node,pos.x,pos.y,pos.z,delta.x,delta.y,delta.z,delta.w)
  v:setOriginalTransform(pos.x,pos.y,pos.z,q.x,q.y,q.z,q.w)
  -- Scale 0 replaces the old vehicle's momentum, including wheel motion.
  v:applyClusterVelocityScaleAdd(node,0,f.x*speed,f.y*speed,f.z*speed)
end

local function promote(i,c)
  local g=brain.ghosts[i]
  if not c or c.active or c.cfg~=g.c then return false end
  local v=owned(c)
  if not v then return false end
  -- Use the last rendered transform, including bank, pitch and suspension
  -- offset, instead of snapping back to the raw road centreline.
  local pos,f,u=brain.frame(g)
  pos=pos+u*0.015
  local speed=max(0,min(60,g.v))
  local ok,err=pcall(function()
    v:setActive(1)
    placeRolling(v,pos,f,u,speed)
    pcall(paint,v,g.paints)
    -- setMode already requests the map, enables legal speeds and lane
    -- following. A second ai.reset would discard that initial plan.
    local cmd='ai.setMode("traffic") input.event("parkingbrake",0,"FILTER_AI",nil,nil,nil,"ai") input.event("throttle",0,"FILTER_AI",nil,nil,nil,"ai") electrics.setLightsState('..(brain.night and 1 or 0)..')'
    local steer=max(-0.75,min(0.75,-math.atan((g.yawRate or 0)*2.65/max(2,speed))/0.58))
    -- Clear stale service-brake input on a rolling car, while keeping
    -- intentional stopping and emergency braking intact.
    local brake=(speed<=0.25 or (g.a or 0)<-2.5) and max(0,min(1,-(g.a or 0)/8)) or 0
    cmd=cmd..string.format(' ai.setAggression(%.3f) input.event("steering",%.4f,"FILTER_AI",nil,nil,nil,"ai") input.event("brake",%.4f,"FILTER_AI",nil,nil,nil,"ai")',g.aggression or 0.3,steer,brake)
    cmd=cmd..' electrics.stop_turn_signal()'
    if g.blink=='left' or g.blink=='right' then cmd=cmd..' electrics.set_'..g.blink..'_signal(true,true)' end
    if speed>0.25 then cmd=cmd..wheelCommand(speed) end
    v:queueLuaCommand(cmd)
  end)
  if not ok then retire(c) warn(err) return false end
  c.active,c.paints,c.since,c.night=true,g.paints,clock,brain.night
  c.driver={pace=g.pace,headway=g.headway,aggression=g.aggression,odo=g.odo or 0,
    reaction=g.reaction,driveAccel=g.driveAccel}
  c.cfg.reserved=(c.cfg.reserved or 0)+1
  brain.removeGhost(i)
  c.distance,c.travel,c.lastX,c.lastY=nil,0,pos.x,pos.y
  if speed>=3 then
    checks[c.id]={car=c,pos=pos,dir=f,speed=speed,at=clock,
      clear=(g.a or 0)>=-0.4 and (g.cause==nil or g.cause=='free')}
  end
  M.reuses=M.reuses+1
  M.promoted=M.promoted+1
  return true
end

-- Relative closest approach in the next 3.25 seconds. A vehicle crossing
-- the player's path gets priority over a closer, departing vehicle. Reject
-- other decks, and leave enough time to try another candidate on a busy road.
function M.priority(focus,g)
  local x,y=g.x-focus.x,g.y-focus.y
  local d2=x*x+y*y
  local d=sqrt(d2)
  local vx=(g.hx or 0)*g.v-(focus.vx or 0)
  local vy=(g.hy or 0)*g.v-(focus.vy or 0)
  local dot=x*vx+y*vy
  if dot>=0 then return d+min(18,dot/max(1,d)),false end
  local t=-dot/max(0.01,vx*vx+vy*vy)
  local miss2=(x+vx*t)^2+(y+vy*t)^2
  local dz=(g.z or 0)-(focus.z or g.z or 0)
  local slope=g.pitch or (g.e and g.e.dz) or 0
  local deck=abs(dz+(slope*g.v-(focus.vz or 0))*t)
  if t<=3.25 and miss2<16 and deck<3.2 then
    return t*7+sqrt(miss2)+d*0.04-28,true
  end
  if abs(dz)>6 and deck>4 then return d+100,false end
  return d-min(18,-dot/max(1,d)*0.55),false
end
-- A recycled vehicle can finish activating one frame late. Only restore
-- a lost launch if the vehicle is still motionless at the handoff pose.
-- Never override a later stop, a damaged car, an obstacle or player input.
local function checkRolling(focus,vehicles,api)
  if not next(checks) then return end
  players.snapshot(occupied)
  for id,r in pairs(checks) do
    local c=r.car
    local elapsed=clock-r.at
    if elapsed>=0.012 then
      checks[id]=nil
      local v=cars[id]==c and c.active and owned(c)
      if v and elapsed<=0.11 and not damaged(c) then
        local p,f,vel=v:getPosition(),v:getDirectionVector(),v:getVelocity()
        local forward=vel.x*f.x+vel.y*f.y+vel.z*f.z
        -- Some first-frame velocity reads include the entire pool teleport.
        -- Discard the impossible sample and observe once more without pushing.
        local invalid=vel.x^2+vel.y^2+vel.z^2>150^2
        if not invalid then
          roll.checked=roll.checked+1
          roll.lastTarget,roll.lastForward=r.speed,forward
        end
        if invalid then
          if not r.resampled then r.resampled=true checks[id]=r end
        elseif forward>=0.6*r.speed then
          if r.retry then roll.confirmed=roll.confirmed+1 end
        elseif forward<0.6 then
          roll.lost=roll.lost+1
          local free=r.clear and not r.retry and elapsed<=0.085 and
            (p.x-r.pos.x)^2+(p.y-r.pos.y)^2+(p.z-r.pos.z)^2<0.25^2 and
            vel.x^2+vel.y^2+vel.z^2<0.6^2 and
            f.x*r.dir.x+f.y*r.dir.y+f.z*r.dir.z>0.98 and
            (focus.x-p.x)^2+(focus.y-p.y)^2>12^2 and
            (not api.collisionReady or api.collisionReady(p.x,p.y,4)~=false)
          if free then
            local clearance=max(12,r.speed*1.25)
            for _,o in ipairs(vehicles) do
              if o.id~=id and abs(o.z-p.z)<3 then
                local dx,dy=o.x-p.x,o.y-p.y
                local along=dx*f.x+dy*f.y
                if along>-4 and along<clearance and abs(dx*f.y-dy*f.x)<2.8 then free=false break end
              end
            end
          end
          if free then
            -- Set an absolute target once. Never add velocity to a moving
            -- car, or keep feeding throttle while native traffic AI brakes.
            v:applyClusterVelocityScaleAdd(v:getRefNodeId(),0,f.x*r.speed,f.y*r.speed,f.z*r.speed)
            v:queueLuaCommand(wheelCommand(r.speed))
            roll.corrected=roll.corrected+1
            r.at,r.retry=clock,true
            checks[id]=r
          end
          if roll.lost<=5 or roll.lost%25==0 then
            log('I','beamngEarth.ghosttraffic',string.format('Rolling handoff %s target %.1f measured %.1f m/s after %.0f ms (%s)',
              c.cfg.key,r.speed,forward,elapsed*1000,free and 'restored once' or 'left with AI'))
          end
        end
      end
    end
  end
end
local nearest,scores,risks={},{},{}
M.predicted=0

-- Find a compatible physical car before giving up any active one. If an
-- adaptive cap is full, a parked match may still need a distant car to yield.
local function assignment(cfg,full,far)
  local slot=available[cfg]
  if slot then
    if not full then return slot end
    if far then return slot,far end
  else
    local donor=donors[cfg]
    if donor then return donor,donor end
  end
end

function M.update(dt,focus,vehicles,opts,api,room)
  clock=clock+dt
  stoppedFor=focus.stopped and stoppedFor+dt or 0
  checkRolling(focus,vehicles,api)
  -- A rolling check can land between two maintenance frames. Retry a
  -- deferred stationary preload on the next grant, independent of cadence.
  if clock<nextPass and not (preloadWaiting and room~=false) then return end
  preloadWaiting=false
  nextPass=clock+(((focus.vx or 0)^2+(focus.vy or 0)^2>400) and 0.055 or 0.10)
  -- Adaptive traffic sets the active count. It does not reduce the reserve.
  local capacity=min(opts.physicsCars,opts.ghosts)
  local limit=min(capacity,opts.activeLimit or opts.ghosts)
  if capacity==0 and not next(cars) then return end
  players.snapshot(occupied)
  clear(available)
  clear(loaded)
  clear(donors)
  local far
  local n=M.count()
  for _,c in pairs(cars) do
    local v=owned(c)
    if v and c.release and not c.active then
      retire(c)
    elseif v and c.active then
      local p=v:getPosition()
      local d=sqrt((p.x-focus.x)^2+(p.y-focus.y)^2)
      if c.lastX then
        local moved=sqrt((p.x-c.lastX)^2+(p.y-c.lastY)^2)
        if moved<20 then c.travel=c.travel+moved end
      end
      c.lastX,c.lastY=p.x,p.y
      local away=c.distance and d>c.distance+0.04
      local closing=c.distance and d<c.distance-0.04
      c.distance,c.away=d,away
      if c.night~=brain.night then
        v:queueLuaCommand('electrics.setLightsState('..(brain.night and 1 or 0)..')')
        c.night=brain.night
      end
      -- A car moving out of range can return early. Hold a buffer for cars
      -- hovering on the boundary, and always protect cars right beside us.
      local release=opts.promoteDist+((away and clock-c.since>0.8) and 8 or 34)
      if (d>release or n>limit) and demote(c,v,p,d,opts,n>limit) then
        n=n-1
      elseif d>=max(40,opts.promoteDist*0.65) and not closing and clock-c.since>0.8 and not damaged(c) then
        local old=donors[c.cfg]
        if not old or d>old.distance then donors[c.cfg]=c end
        if not far or d>far.distance then far=c end
      end
    end
  end
  local active,total=M.count()
  if total>capacity then
    for _,c in pairs(cars) do
      if total<=capacity then break end
      if not c.active then retire(c) total=total-1 end
    end
  end
  if capacity==0 then return end
  for _,c in pairs(cars) do
    loaded[c.cfg]=(loaded[c.cfg] or 0)+1
    if not c.active then available[c.cfg]=c end
  end
  -- New slots become eligible on the following pass, after deactivation.
  if room~=false then
    preload(focus,vehicles,total,capacity,api)
  elseif total<capacity and stoppedFor>=1 and clock>=nextSpawn then
    preloadWaiting=true
  end
  local full=active>=limit
  if limit==0 or (full and not far) then return end
  local size,range=0,opts.promoteDist^2
  for i,g in ipairs(brain.ghosts) do
    local d=(g.x-focus.x)^2+(g.y-focus.y)^2
    if d<range and d>36 and not g.deadEnd and (not g.leaving or brain.time>=g.leaving) then
      local slot,donor=assignment(g.c,full,far)
      if slot then
        local score,risk=M.priority(focus,g)
        local delay=risk and 0.65 or 3
        if clock-(g.returned or -10)>delay and (size<6 or score<scores[6])
          and (not donor or d<(donor.distance-18)^2 or (risk and donor.distance>opts.promoteDist*0.8 and donor.away)) then
          size=min(6,size+1)
          local j=size
          while j>1 and score<scores[j-1] do
            nearest[j],scores[j],risks[j]=nearest[j-1],scores[j-1],risks[j-1]
            j=j-1
          end
          nearest[j],scores[j],risks[j]=i,score,risk
        end
      end
    end
  end
  for k=1,size do
    local i=nearest[k]
    local g=brain.ghosts[i]
    local slot,donor=assignment(g.c,full,far)
    if slot and suitable(g,vehicles,api) then
      if donor then
        local v=owned(donor)
        if not v or not demote(donor,v,v:getPosition(),donor.distance,opts,false) then return end
      end
      if promote(i,slot) then
        if risks[k] then M.predicted=M.predicted+1 end
        if donor then M.recycled=M.recycled+1 end
        return
      end
      if donor then return end
    end
  end
end
return M
