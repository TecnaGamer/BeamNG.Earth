-- Hybrid traffic for BeamNG.Earth. The Earth settings page owns persistent values.
local M={}
local roads=require('beamngEarth/ghosts/roads')
local brain=require('beamngEarth/ghosts/brain')
local lamps=require('beamngEarth/ghosts/lamps')
local fleet=require('beamngEarth/ghosts/fleet')
local physics=require('beamngEarth/ghosts/physics')
local city=require('beamngEarth/ghosts/city')
local curb=require('beamngEarth/ghosts/curb')
local planned,hour,modelBand
local opts={source='stock',living=false,parked=20,adaptive=false,enabled=true,ghosts=72,radius=320,physicsCars=6,promoteDist=100,beams=6,wheels=6}
local clock=os.clockhp or os.clock
local interval=1/60
local phase,skipped,updates,motionFrames=0,0,0,0
local motionMs,settingsTime,workTime=0,0,0
local nextExternal,external,timeFactor=0,false,1
local job,prepared,filled,initial,warning,failed
local pending,quiet,reloads,goal,stepTime,hasProfile={},0,0,nil,0,false
local function resetAmount()
  goal,opts.activeLimit,stepTime,hasProfile=nil,nil,0,false
end
local warmup,spawnDelay=0,0
local status='Waiting for BeamNG.Earth'
local sinceNight,retained,rebuilds=10,0,0
local lastX,lastY,expectedAnchor
local focus,cam,vehicles={},{},{}
local function note(level,text) log(level,'beamngEarth_ghosttraffic',text) end
local function warn(api,msg)
  status=msg
  if warning~=msg then
    warning=msg
    note('W',msg)
    if api.notify then api.notify('Earth traffic - '..msg,8) end
  end
end
local function clearMap(keepPool)
  resetAmount()
  curb.clear(false)
  modelBand=nil
  if keepPool then physics.parkAll() else physics.reset(false) planned=nil end
  if job or roads.source or #brain.ghosts>0 then
    lamps.release()
    brain.swapGraph(nil)
  end
  job,lastX,lastY,retained=nil,nil,nil,0
  initial,warmup,spawnDelay=true,0,0
end
local function reset(levelGone)
  resetAmount()
  phase,timeFactor,settingsTime,workTime=0,1,0,0
  curb.clear(levelGone)
  planned,hour,modelBand=nil,nil,nil
  physics.reset(levelGone)
  if levelGone then lamps.clear() else lamps.release() end
  brain.destroyObjects(levelGone)
  roads.install(nil)
  prepared,filled,initial,failed,warning=false,false,true,false,nil
  job,lastX,lastY,expectedAnchor=nil,nil,nil,nil
  sinceNight,retained,rebuilds=10,0,0
  warmup,spawnDelay=0,0
end
local settingsKeys={source='ghostTrafficSource',living='ghostTrafficLiving',parked='ghostTrafficParked',adaptive='adaptiveTraffic',enabled='ghostTraffic',ghosts='ghostTrafficAmount',radius='ghostTrafficRadius',physicsCars='ghostTrafficPhysics',promoteDist='ghostTrafficDistance',beams='ghostTrafficBeams',wheels='ghostTrafficWheels'}
-- Keep the last applied settings while a slider is moving. Menu time
-- continues while simulation is paused. A toggle always takes effect at once.
local function readOptions(dt,first)
  local settings=rawget(_G,'beamngEarth_settings')
  if not settings then return end
  local changed,moved=false,false
  for key,name in pairs(settingsKeys) do
    local value=settings.get(name)
    if value==nil then value=opts[key] end
    if type(value)=='number' then value=math.floor(value+0.5) end
    if value~=pending[key] then moved=true pending[key]=value end
    if value~=opts[key] then changed=true end
  end
  if not changed then quiet=0 return end
  if moved then quiet=0.35 else quiet=math.max(0,quiet-dt) end
  if not first and quiet>0 and pending.enabled==opts.enabled and pending.adaptive==opts.adaptive and pending.living==opts.living then return end
  local newFleet=pending.source~=opts.source
  for key in pairs(settingsKeys) do opts[key]=pending[key] end
  quiet=0
  if first then return end
  reloads=reloads+1
  if newFleet or failed or not opts.enabled or prepared=='missing' then
    reset(false)
    return
  end
  physics.parkAll()
  planned,hour,modelBand,filled=nil,nil,nil,false
  sinceNight=10
  curb.clear(false)
  lamps.release()
  brain.recycle()
  resetAmount()
  initial,warmup,spawnDelay,retained=true,0,0,0
  note('I','Reloaded hybrid traffic after settings changed')
end
function M.onExtensionLoaded()
  reset(false)
  reloads,quiet,skipped,updates,motionFrames,nextExternal,external=0,0,0,0,0,0,false
  readOptions(0,true)
end

-- The profile belongs to the installed snapshot, even while a newer graph
-- is being built. The hybrid pool has its own cap, independent of stock AI.
local lastProfile
local function amount(nav,sim)
  local profile=opts.adaptive and roads.source.trafficProfile or nil
  local target=profile and nav.adaptiveTarget(profile.target,opts.ghosts,timeFactor)
  local first=target~=nil and not hasProfile
  if target~=nil then lastProfile,hasProfile=target,true end
  local base=hasProfile and lastProfile or opts.ghosts
  -- Build 800 already folds the time of day into an adaptive target.
  -- Living Cities still controls vehicle weights, parking and departures.
  local factor=opts.living and not hasProfile and city.factor(hour) or 1
  goal=math.min(opts.ghosts,math.floor(base*factor+0.5))
  if base>0 then goal=math.max(1,goal) end
  if first or not opts.activeLimit then
    opts.activeLimit,stepTime=goal,0
  elseif sim>0 and goal~=opts.activeLimit then
    stepTime=stepTime+sim
    if stepTime>=nav.ADAPTIVE_STEP_S then
      opts.activeLimit=nav.adaptiveStep(opts.activeLimit,goal)
      stepTime=0
    end
  elseif goal==opts.activeLimit then stepTime=0 end
  return opts.activeLimit
end
function M.onVehicleDestroyed(id) physics.forget(id) end
function M.onVehicleSwitched(_,id) physics.take(id) end
function M.onBeamNGEarthRebased(info)
  expectedAnchor=info.anchorId
  job=nil
  lastX,lastY=nil,nil
  if info.purpose=='teleport' or info.purpose=='view' then clearMap(true) end
end
function M.onBeamNGEarthTeleported() clearMap(true) end
function M.onBeamNGEarthContentChanged(info)
  local k=info and info.kinds
  if roads.ready and k and (k.collision or k.roads) then brain.invalidateGround() end
end
function M.onClientStartMission() reset(false) end
function M.onClientEndMission() reset(true) end
function M.onExtensionUnloaded() reset(false) end
function M.restart() reset(false) end

local function view(snapshot)
  -- The camera only controls detail and visibility. Even in free camera
  -- mode physics loading follows the player's actual speed and position.
  cam.pos = core_camera.getPosition()
  local dir = core_camera.getForward()
  cam.fwd = vec3(dir.x,dir.y,0):normalized()
  cam.cosHalf = .55
  local driver = getPlayerVehicle(0)
  local point = driver and driver:getPosition() or cam.pos
  local velocity = driver and driver:getVelocity()
  focus.stopped = velocity ~= nil and velocity:length() < .2
  focus.vx, focus.vy, focus.vz = 0, 0, 0
  if velocity then focus.vx, focus.vy, focus.vz = velocity.x, velocity.y, velocity.z end
  if lastX and (point.x-lastX)^2+(point.y-lastY)^2>120^2 then clearMap(true) end
  lastX,lastY = point.x,point.y
  focus.x,focus.y,focus.z = point.x,point.y,point.z
  if not snapshot then return end
  local count, extent = 0, (opts.radius+80)^2
  for index=be:getObjectCount()-1,0,-1 do
    local vehicle = be:getObject(index)
    if vehicle and be:getObjectActive(vehicle:getId()) then
      local id = vehicle:getId()
      local px,py,pz = be:getObjectPositionXYZ(id)
      if px and (px-point.x)^2+(py-point.y)^2<extent then
        count=count+1
        local entry=vehicles[count] or {}
        entry.x,entry.y,entry.z,entry.id=px,py,pz,id
        entry.vx,entry.vy=be:getObjectVelocityXYZ(id)
        vehicles[count]=entry
      end
    end
  end
  for index=#vehicles,count+1,-1 do vehicles[index]=nil end
end

local function sync(graph,nav)
  if graph==roads.source then job=nil return end
  local moved=roads.source and roads.source.anchor~=graph.anchor
  if not job or job.source~=graph then
    local count=0
    local function step()
      count=count+1
      if count%128==0 then coroutine.yield() end
    end
    job={source=graph,run=coroutine.wrap(function() return roads.build(graph,nav,step) end)}
  end
  local start=clock()
  repeat
    local snapshot=job.run()
    if snapshot then
      if moved or #snapshot.edges==0 then lamps.release() end
      retained=brain.swapGraph(snapshot)
      if #snapshot.edges==0 then
        physics.parkAll()
        curb.clear(false)
        resetAmount()
      end
      rebuilds=rebuilds+1
      if retained==0 then initial,warmup,spawnDelay=true,0,0 end
      job=nil
      note('I',string.format('Graph %s, %d directed links, %d cars retained',tostring(graph.serial),#roads.edges,retained))
      return
    end
  until clock()-start>0.0008
end

-- The governor can postpone streaming. An existing car must keep driving,
-- including on frames between the 60 Hz maintenance requests.
local function move(sim,api,room)
  local start=clock()
  if brain.decisionDue(sim) then
    local controller=extensions.core_trafficSignals
    brain.signals=controller and controller.getMapNodeSignals and controller.getMapNodeSignals()
  end
  brain.update(sim,focus,cam,opts,vehicles,room)
  motionMs=(clock()-start)*1000
  motionFrames=motionFrames+1
  physics.update(sim,focus,vehicles,opts,api,room)
end

local function tick(dt,sim,room,due)
  local api=rawget(_G,'beamngEarth_api')
  if not opts.enabled and not prepared and not failed and not job and not roads.source then
    local settings=rawget(_G,'beamngEarth_settings')
    if not settings or not settings.get('ghostTraffic') then return end
  end
  settingsTime=settingsTime+dt
  if due then
    readOptions(settingsTime,false)
    settingsTime=0
  end
  if failed then return end
  if not opts.enabled or not (api and api.inWorld()) then
    if prepared or job or roads.source then reset(false) end
    status=opts.enabled and 'Waiting for BeamNG.Earth' or 'Disabled'
    return
  end
  local mp=rawget(_G,'MPCoreNetwork')
  if mp and mp.isMPSession and mp.isMPSession() then
    if prepared or job or roads.source then reset(false) end
    status='Single player only'
    return
  end
  -- Build 800 can refresh the separate Ghost Traffic extension. Yield to
  -- an active external fleet without starting, stopping or changing that mod.
  local other=rawget(_G,'ghostTraffic')
  if other and type(other.stats)=='function' then
    nextExternal=nextExternal-dt
    if nextExternal<=0 then
      nextExternal=.5
      local ok,data=pcall(other.stats)
      local state=ok and type(data)=='table' and data.state
      external=state=='run' or state=='objects' or state=='pool'
    end
  else
    nextExternal,external=0,false
  end
  if external then
    if prepared or job or roads.source then reset(false) end
    status='Paused for external Ghost Traffic'
    return
  end
  if api.rebasing() then return end
  if not api.ready() then clearMap(true) status='Waiting for Earth terrain' return end
  local nav=require('beamngEarth/navgraph')
  local graph=nav.graph()
  if not graph or (expectedAnchor and graph.anchor~=expectedAnchor) then
    clearMap(true)
    status='Waiting for the Earth road graph'
    return
  end
  if not require('beamngEarth/roads').enabled then
    clearMap()
    status='Enable roads in Earth settings'
    return
  end
  if sim<=0 and not job and roads.source==graph and status=='Driving' and opts.activeLimit~=nil then return end
  if not room and (sim<=0 or (not filled and #brain.ghosts==0) or not roads.ready or status~='Driving') then return end
  view(due or brain.decisionDue(sim))
  if room then sync(graph,nav) end
  if roads.source and graph.anchor~=roads.source.anchor then return end
  if not roads.ready then
    status=job and 'Building road network' or 'Waiting for drivable roads'
    return
  end
  sinceNight=sinceNight+dt
  workTime=math.min(1,workTime+sim)
  if not room then
    -- Still on the installed snapshot, and never across a changed anchor.
    move(sim,api,false)
    return
  end
  if sinceNight>=1 then
    local lights=require('beamngEarth/nightlights')
    local night=lights.isNight()==true
    hour=opts.living and lights.hour and lights.hour() or nil
    timeFactor=opts.adaptive and nav.timeFactor() or 1
    brain.night=night
    sinceNight=0
  end
  if not prepared then
    prepared=fleet.prepare(brain.cfgs,opts.source) and 'ok' or 'missing'
    if opts.source~='stock' and fleet.agentCount==0 and prepared=='ok' then
      warn(api,'Agent Traffic unavailable. Using BeamNG cars. Enable the mod and restart the Earth server and game.')
    end
  end
  if prepared=='missing' then
    warn(api,'Missing Earth ambient shapes or BeamNG simple_traffic configurations.')
    return
  end
  local workDt=workTime
  workTime=0
  local limit=amount(nav,workDt)
  local band=opts.living and (hour and hour>=7 and hour<18 and 'day' or 'night') or 'standard'
  if opts.living and modelBand and modelBand.source~=roads.source then modelBand=nil end
  if not planned or not modelBand or modelBand.period~=band then
    for _,cfg in ipairs(brain.cfgs) do
      cfg.weight=opts.living and city.weight(cfg.key,roads.source,hour) or 1
    end
    physics.plan(math.min(opts.physicsCars,opts.ghosts))
    planned=true
    modelBand={period=band,source=opts.living and roads.source or nil}
    filled=false
  end
  if filled~=limit then
    if fleet.fill(brain.cfgs,limit,opts.physicsCars>0,opts.wheels) then
      filled=limit
    elseif not filled and #brain.ghosts==0 then status='Preparing Earth models' return end
  end
  if status~='Driving' then
    status='Driving'
    note('I',string.format('Using %d local shapes in %d configurations',fleet.nativeCount,#brain.cfgs))
  end
  if sim<=0 then return end
  move(sim,api,true)
  local target=math.max(0,limit-physics.count())
  curb.update(workDt,focus,vehicles,opts,api,target)
  while #brain.ghosts>target do
    local far,dist=1,-1
    for i,g in ipairs(brain.ghosts) do
      local d=(g.x-focus.x)^2+(g.y-focus.y)^2
      if d>dist then far,dist=i,d end
    end
    brain.removeGhost(far)
  end
  spawnDelay=spawnDelay-workDt
  if #brain.ghosts<target and spawnDelay<=0 then
    local added=brain.populate(focus,cam,target,initial and 32 or 55,opts.radius,initial and 8 or 3,initial,vehicles)
    warmup=warmup+1
    if #brain.ghosts>=target or added==0 or warmup>=math.ceil(target/8)+3 then initial=false end
    if added==0 then spawnDelay=0.12 end
  end
end

function M.stats()
  local active,pool=physics.count()
  return {status=status,rolling=physics.roll,real=active,pool=pool,parked=pool-active,standby=pool-active,
    parkedCars=curb.count,departures=curb.departures,predicted=physics.predicted,living=opts.living,hour=hour,
    poolTarget=opts.enabled and math.min(opts.physicsCars,opts.ghosts) or 0,recycled=physics.recycled,loads=physics.loads,reuses=physics.reuses,promoted=physics.promoted,demoted=physics.demoted,ghosts=#brain.ghosts,models=#brain.cfgs,links=#roads.edges,
    adaptive=opts.adaptive,goal=goal,target=opts.activeLimit,reloads=reloads,pending=quiet>0,capacity=filled or 0,
    graphs=rebuilds,kept=retained,left=roads.left,night=brain.night,lights=lamps.n,nativeModels=fleet.nativeCount,
    source=opts.source,agentModels=fleet.agentCount or 0,updates=updates,deferred=skipped,motionFrames=motionFrames}
end
-- Core calls this after roads and before far-field streaming. No independent
-- onUpdate hook: a denied frame must never run a second copy of the work.
function M.wantsFrame()
  if opts.enabled or prepared or job or roads.source then return true end
  local settings=rawget(_G,'beamngEarth_settings')
  return settings and settings.get('ghostTraffic')==true
end

function M.advanceFrame(dtReal,dtSim,gov)
  local settings=rawget(_G,'beamngEarth_settings')
  local enabled=settings and settings.get('ghostTraffic')
  if not enabled and not opts.enabled then return end
  dtReal=math.max(0,dtReal or 0)
  local sim=math.min(.10,math.max(0,dtSim or 0))
  phase=phase+dtReal
  local due=not enabled or phase+1e-9>=interval
  if due then phase=math.max(0,phase-interval)%interval end
  local kind=(not prepared or not filled) and 'hybridSetup' or 'hybridTraffic'
  local room=enabled and due and (not gov or gov:try(kind,'near'))
  if enabled and due and not room then skipped=skipped+1 end
  if not due and (sim==0 or (not filled and #brain.ghosts==0)) then return end
  local before,loads=clock(),physics.loads
  motionMs=0
  local ok,err=xpcall(tick,debug.traceback,dtReal,sim,room,due)
  if enabled and gov then
    local total=math.max(0,(clock()-before)*1000)
    -- Motion is time based. Debit the frame directly, like Earth's other
    -- moving scenery, without teaching the streaming estimator to skip it.
    local motion=room and math.min(total,motionMs) or total
    -- Cover a slow frame without driving the token balance ever more
    -- negative. The remaining time still counts against the frame cap.
    local debit=math.min(motion,math.max(0,gov.tokens or motion))
    if debit>0 then gov:chargeMotion(debit) end
    if motion>debit then gov:noteOther(motion-debit) end
    if room then
      if physics.loads~=loads then kind='hybridSetup' end
      gov:charge(kind,total-motion,'near')
    end
  end
  if room then updates=updates+1 end
  if not ok then
    note('E',tostring(err))
    pcall(reset,false)
    failed=true
    status='Stopped after an error. See beamng.log and toggle hybrid traffic to retry.'
  end
end
return M
