-- Exercise the installed controller with real routing, drawing, city and pool
-- modules. The only file lookups allowed here are shipped shapes and stock PCs.
local dir=arg[0]:match('^(.*)[/\\]') or '.'
local T=dofile(dir..'/testlib.lua')
local S=dofile(dir..'/stubs.lua')
math.randomseed(776)
function log(level,tag,msg) if level=='E' then error(msg) end end
local main=require('beamngEarth/ghosttraffic')
local nav=require('beamngEarth/navgraph')
local roads=require('beamngEarth/ghosts/roads')
local sim=require('beamngEarth/ghosts/brain')
local fleet=require('beamngEarth/ghosts/fleet')
local parking=require('beamngEarth/parking')
local enabled=require('beamngEarth/roads')
local lights=require('beamngEarth/nightlights')
local settings={ghostTraffic=true,ghostTrafficAmount=32,ghostTrafficPhysics=0,ghostTrafficBeams=2,
  ghostTrafficParked=1,ghostTrafficWheels=2,ghostTrafficRadius=300}
beamngEarth_settings={get=function(k) return settings[k] end}
local function yes() return true end
beamngEarth_api={inWorld=yes,ready=yes,collisionReady=yes,rebasing=function() return false end}
local pos=vec3(0,0,0)
core_camera={getPosition=function() return pos end,getForward=function() return vec3(1,0,0) end}
function getPlayerVehicle() end
be={getObjectCount=function() return 0 end,getSurfaceHeightBelow=function() return 0 end}
extensions={}
local art='/levels/beamng_earth/art/shapes/beamngEarth/ambient/'
local function asset(file)
  assert(file:sub(1,#art)==art,file)
  local f=assert(io.open(dir..'/../beamng_earth'..file,'rb'))
  f:close()
  return true
end
function FS:fileExists(file) return file:match('^/vehicles/simple_traffic/[%w_]+%.pc$') or asset(file) end
loadJsonMaterialsFile=asset
local function graph(dx,left)
  local net={nodes={},edges={},rules={rightHandDrive=left},anchor=dx,trafficProfile={target=13}}
  for i=-8,8 do
    net.nodes[i]={i*50+dx,0,0,3.5}
    if i>-8 then net.edges[#net.edges+1]={i-1,i,0,1,1,13,1,3.5} end
  end
  return net
end
local data=graph(0,false)
nav.graph=function() return data end
enabled.enabled=true
lights.isNight=yes
lights.hour=function() return 3 end
parking.enabled=true
local tile={rows={{40,16,0,0,1,2.55,6}}}
parking.ambientTiles=function() return {tile} end
parking.hasAmbientTile=function(t) return tile==t end
local function tick(n)
  for i=1,n do main.advanceFrame(.05,.05) end
  return main.stats()
end
main.onExtensionLoaded()
local stats=tick(70)
T.check(stats.ghosts==32 and stats.real==0 and stats.models==8,'fresh start without generated user files')
T.check(stats.parkedCars==1 and stats.lights==2,'parking and night detail')
T.check(#S.liveOf('SpotLight')==2,'bounded lamp pool')
for _,o in ipairs(S.liveOf('TSStatic')) do asset(o.fields.shapeName) end
-- Denying streaming cannot freeze an existing fleet. No extra meshes,
-- population work, graph rebuild or physics preload may run on denied frames.
local allow,tries,charges,motion=false,0,0,0
local gov={tokens=0}
function gov:try(kind,lane)
  assert(lane=='near' and (kind=='hybridTraffic' or kind=='hybridSetup'))
  tries=tries+1
  return allow
end
function gov:charge(kind,ms,lane)
  assert(allow and ms>=0 and lane=='near')
  charges=charges+1
end
function gov:chargeMotion(ms) motion=motion+ms end
function gov:noteOther(ms) motion=motion+ms end
local writes,at=S.calls.setPosRot,sim.time
local moving
for _,g in ipairs(sim.ghosts) do
  if g.x>0 and (not moving or g.v>moving.v) then moving=g end
end
assert(moving,'expected traffic in front of the camera')
local start,frames=moving.odo,main.stats().motionFrames
local rendered=moving.obj.pos.x
local graphCount=stats.graphs
data=graph(0,false)
local count=#S.liveOf('TSStatic')
for i=1,120 do
  main.advanceFrame(1/120,1/120,gov)
  T.check(moving.obj.pos.x~=rendered,'visible car moves on every denied render frame')
  rendered=moving.obj.pos.x
end
T.check(math.abs(sim.time-at-1)<1e-6 and moving.odo-start>4,'a full second without starvation')
T.check(main.stats().motionFrames-frames==120 and tries==60 and charges==0,'separate motion and maintenance')
T.check(main.stats().graphs==graphCount and #S.liveOf('TSStatic')==count,'no denied graph or model work')
T.check(S.calls.setPosRot>writes and motion>0,'motion is still billed')
at=sim.time
for i=1,12 do main.advanceFrame(1/60,0,gov) end
T.check(sim.time==at,'paused simulation stays paused')
allow=true
gov.tokens=2
main.advanceFrame(.05,.05,gov)
T.check(charges==1 and math.abs(sim.time-at-.05)<.00001,'no movement replay on recovery')
T.check(main.stats().graphs>graphCount,'deferred snapshot installed on grant')
local runs=main.stats().updates
for i=1,120 do main.advanceFrame(1/120,1/120,gov) end
T.check(main.stats().updates-runs==60 and charges==61,'maintenance capped at 60 Hz')
T.check(math.abs(sim.time-at-1.05)<.00001,'retain elapsed simulation time')
local real=require('beamngEarth/governor').new({clock=function() return 0 end})
local seen=false
for i=1,70 do
  real:beginFrame(main.wantsFrame(),16.67)
  main.advanceFrame(1/60,1/60,real)
  seen=seen or real.frameKinds.hybridTraffic~=nil
end
T.check(seen,'real governor grants traffic work on an otherwise idle map')
local old=sim.ghosts[1]
local before=old.x
data=graph(500,false)
pos.x=500
main.onBeamNGEarthRebased({anchorId=500})
stats=tick(1)
T.check(stats.kept>0 and math.abs(old.x-before-500)<2,'streaming keeps link progress through origin shift')
settings.adaptiveTraffic=true
stats=tick(40)
T.check(stats.target==13 and stats.ghosts==13,'adaptive profile')
local previousFactor=nav.timeFactor
nav.timeFactor=function() return .4 end
settings.ghostTrafficLiving=true
stats=tick(40)
T.check(stats.target==5,'adaptive time factor applied once with Living Cities')
nav.timeFactor=previousFactor
local reloads=stats.reloads
settings.ghostTrafficAmount=15
tick(2)
settings.ghostTrafficAmount=21
stats=tick(20)
T.check(stats.reloads==reloads+1,'coalesce edits')
settings.ghostTraffic=false
allow=false
local requests=tries
main.advanceFrame(.05,.05,gov)
T.check(not main.wantsFrame() and tries==requests,'disable releases immediately without a budget request')
T.check(#S.liveOf('TSStatic')==0 and #S.liveOf('SpotLight')==0,'disable releases every render object')
local count=S.calls.setPosRot
tick(10)
T.check(S.calls.setPosRot==count,'disabled simulation idle')
settings.ghostTraffic=true
settings.ghostTrafficLiving=false
settings.adaptiveTraffic=false
data=graph(500,true)
stats=tick(60)
T.check(stats.ghosts>0 and stats.left,'left driving after restart')
data={nodes={},edges={},anchor=500}
stats=tick(1)
T.check(stats.ghosts==0 and stats.lights==0,'empty road window')
main.onExtensionUnloaded()

local function load(net)
  sim.swapGraph(roads.build(net,nav,function() end))
end
local tiny=graph(0,false)
tiny.edges[1]={-8,-7,1,2,0,18,1,3.5}
load(tiny)
local first=roads.nodes[-8].to[-7]
T.check(not roads.nodes[-7].to[-8] and #first.lanes==2,'one way')
T.check(roads.laneLat(first,0,1)>0 and roads.laneLat(first,0,2)<0,'centred one way lanes')
local east=roads.nodes[0].to[1]
local west=roads.nodes[1].to[0]
local _,y1=roads.point(east,4,east.lanes[1])
local _,y2=roads.point(west,4,west.lanes[1])
T.check(y1<0 and y2>0,'opposing traffic separated')
fleet.prepare(sim.cfgs)
while not fleet.fill(sim.cfgs,16,false) do end
local car=sim.spawnGhost(sim.cfgs[1],east,13,1,10)
local red={action=2}
sim.signals={[0]={[1]={red}}}
local function drive(n)
  for i=1,n do sim.update(.05,pos,{pos=pos},{radius=800,wheels=0,beams=0},{}) end
end
drive(150)
T.check(car.e==east and car.s<49 and car.v<.5,'stop for red')
red.action=0
drive(70)
T.check(car.e~=east and car.v>1,'restart on green')
local cfg=car.c
cfg.mount={x=.1,y=-.15,z=.47}
local p,f,u=sim.frame(car)
local x=car.x
sim.resumePose(car,p,f,u)
T.check(math.abs(x-car.x)<.001 and math.abs(car.z)<.001,'reference point round trip')
sim.recycle()
local rear=sim.spawnGhost(cfg,east,4,1,9)
local front=sim.spawnGhost(sim.cfgs[2],east,20,1,0)
drive(1)
T.check(rear.a<0 and front.a>=0,'headway braking')
sim.recycle()
-- Exercise the actual render-to-physics boundary as well as the isolated
-- scheduler tests. The mock car's reference node sits 45 cm above ground.
local physical=require('beamngEarth/ghosts/physics')
local qmt={}
qmt.__index=qmt
qmt.__mul=function(_,r) return r end
function qmt:inversed() return self end
function quat() return setmetatable({x=0,y=0,z=0,w=1},qmt) end
function ColorF() return {asLinear4F=function() return {} end} end
local v={id=45}
function v:getId() return self.id end
function v:getPosition() return self.p end
function v:getVelocity() return self.velocity end
function v:getDirectionVector() return vec3(1,0,0) end
function v:getDirectionVectorUp() return vec3(0,0,1) end
function v:getJBeamFilename() return 'simple_traffic' end
function v:getRefNodeId() return 1 end
function v:setActive(active) self.active=active end
function v:getClusterRotationSlow() return quat() end
function v:setClusterPosRelRot(_,x,y,z) self.p=vec3(x,y,z) end
function v:applyClusterVelocityScaleAdd(_,_,x,y,z) self.velocity=vec3(x,y,z) end
function v:setDynDataFieldbyName(_,_,token) self.token=token end
function v:getDynDataFieldbyName() return self.token end
function v:getSpawnWorldOOBB()
  return {getCenter=function() return v.p+vec3(0,0,.3) end,
          getHalfExtents=function() return vec3(.9,2.4,.75) end}
end
function v:setOriginalTransform() end
function v:setMetallicPaintData(t) self.paint=t end
function v:queueLuaCommand(cmd) self.cmd=cmd end
function v:delete() self.deleted=true end
function be:getObjectByID(id) if id==v.id then return v end end
core_vehicles={spawnNewVehicle=function(_,opt) v.p=opt.pos return v end}
map={findClosestRoad=function() return 0,1 end,getMap=function()
  return {nodes={[0]={pos=vec3(0,0,0)},[1]={pos=vec3(50,0,0)}}}
end}
physical.plan(1)
local actor=sim.spawnGhost(sim.cfgs[1],east,25,1,12)
local observer={x=0,y=0,z=0,stopped=true}
local options={physicsCars=1,ghosts=16,promoteDist=75,radius=300}
local function run(dt) physical.update(dt,observer,{},options,beamngEarth_api) end
run(1.1)
T.check(v.active==0 and #sim.ghosts==1,'preload in standby')
observer.stopped=false
run(.15)
T.check(v.active==1 and #sim.ghosts==0 and v.velocity.x==12 and v.paint==actor.paints,'moving transfer')
T.check(math.abs(v.p.z-.465)<.001,'live reference height')
observer.x=180
run(.15)
local returned=sim.ghosts[1]
T.check(returned and returned.c==actor.c and returned.v==12 and returned.paints==actor.paints
  and math.abs(returned.z-.015)<.001,'return to same visual car')
physical.reset(false)
T.check(v.deleted,'remove owned slot')
sim.destroyObjects(false)
T.check(#S.liveOf('TSStatic')==0,'pool cleanup')
local cache='/temp/beamngEarth/shapes/ambient_agent/'
local missing
local model='agent_traffic_eunew1'
local key='fmfiesta_stock'
local pc='/vehicles/'..model..'/'..key..'.pc'
local info={model=model,length=4,width=1.85,F={1.2,.3},R={-1.3,.3}}
function FS:fileExists(path)
  assert(not path:find('%.%.'))
  return path~=missing and not path:find('ambient_stock',1,true)
end
function jsonReadFile(path)
  assert(path==cache..'fleet.json')
  return {recipe=1,cars={[key]=info,['../escape']=info}}
end
loadJsonMaterialsFile=function() return true end
main.onExtensionUnloaded()
settings.ghostTraffic=true
data=graph(500,false)
settings.ghostTrafficSource='agent'
settings.ghostTrafficPhysics=0
main.onExtensionLoaded()
stats=tick(90)
T.check(stats.models==1 and stats.agentModels==1 and stats.ghosts>0,'Agent fleet only')
T.check(sim.cfgs[1].config==pc:sub(2) and sim.cfgs[1].style==cache..key..'.cdae','matching shape and PC')
settings.ghostTrafficSource='mixed'
stats=tick(90)
T.check(stats.models==9 and stats.agentModels==1 and stats.reloads==1,'switch to mixed reloads once')
settings.ghostTrafficSource='stock'
stats=tick(90)
T.check(stats.models==8 and stats.agentModels==0,'back to stock')
for _,o in ipairs(S.liveOf('TSStatic')) do
  T.check(not o.fields.shapeName:find('ambient_agent',1,true),'no Agent shape leaked')
end
missing=pc
settings.ghostTrafficSource='agent'
stats=tick(90)
T.check(stats.agentModels==0 and stats.models==8,'disabled mod ignores stale cache')
missing=cache..key..'_F.cdae'
local roster={}
T.check(fleet.prepare(roster,'mixed') and #roster==8,'missing axle falls back')
ghostTraffic={stats=function() return {state='run'} end}
stats=tick(2)
T.check(stats.ghosts==0 and stats.models==0 and stats.status=='Paused for external Ghost Traffic','avoid duplicate fleets')
ghostTraffic=nil
stats=tick(50)
T.check(stats.ghosts>0,'resume after the external fleet is gone')
main.onExtensionUnloaded()
T.done('Earth ambient vehicles')
