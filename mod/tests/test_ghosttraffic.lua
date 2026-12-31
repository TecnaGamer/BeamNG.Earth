-- luajit mod/tests/test_ghosttraffic.lua
-- Real promotion/demotion code with stubbed BeamNG vehicle and map calls.
local dir = arg[0]:match('^(.*)[/\\]') or '.'
local T = dofile(dir..'/testlib.lua')
dofile(dir..'/stubs.lua')
local brain={ghosts={},night=false}
local cfg={key='vivace_base',config='vehicles/simple_traffic/vivace_base.pc',pool={}}
brain.cfgs={cfg}
local link={a=1,b=2,dx=1,dy=0,dz=0,len=600,lanes={0.5}}
local a,b=vec3(0,0,0),vec3(600,0,0)
local roads={nodes={{x=0,y=0,z=0},{x=600,y=0,z=0}},edgesNear=function() return {link} end,laneLat=function() return 1.7 end}
package.loaded['beamngEarth/ghosts/brain']=brain
package.loaded['beamngEarth/ghosts/roads']=roads
local ph=require('beamngEarth/ghosts/physics')
local foci=require('beamngEarth/collisionfoci')
local settings=require('beamngEarth/settings')
local defaults=settings.defaults()
T.check(defaults.ghostTraffic==false and defaults.ghostTrafficPhysics==6 and defaults.ghostTrafficDistance==100,'Earth defaults')
T.check(settings.validate('ghostTrafficPhysics',-1)==0,'visual-only minimum')
T.check(settings.validate('ghostTrafficDistance',900)==150,'near range bounded')
function brain.frame(g) return vec3(g.x,g.y,0.2),vec3(1,0,0),vec3(0,0,1) end
function brain.place() end
function brain.removeGhost(i) local g=table.remove(brain.ghosts,i) table.insert(g.c.pool,true) end
local function add(x)
  local paint={baseColor={0.2,0.3,0.4,1}}
  local g={c=cfg,x=x,y=-1.7,z=0,v=14,hx=1,hy=0,paints={paint,paint,paint}}
  table.insert(brain.ghosts,g)
  return g
end
function brain.spawnGhost(c,e,s,li,speed,paints)
  T.check(c and e==link and li==1 and speed==14 and paints~=nil,'same model, lane, speed and paint')
  table.remove(c.pool)
  local g=add(s)
  g.c=c
  return g
end
function ColorF() return {asLinear4F=function() return {} end} end
local player=1
-- Identity initial cluster in this fixture. Simulate the async physics reset
-- that follows reset / setPositionRotation even if velocity was written.
local qmt={__mul=function(_,q) return q end}
qmt.__index=qmt
function qmt:inversed() return self end
function quat(x,y,z,w)
  if type(x)=='table' then x,y,z,w=x.x,x.y,x.z,x.w end
  return setmetatable({x=x or 0,y=y or 0,z=z or 0,w=w or 1},qmt)
end
local live={}
local spawned=0
be={getObjectByID=function(_,id) return live[id] end,getPlayerVehicleID=function() return player end,
  getObjectCount=function() return 1 end,getObject=function() return live[100] end,
  getSurfaceHeightBelow=function() return 0 end}
map={findClosestRoad=function() return 1,2 end,getMap=function() return {nodes={{pos=a},{pos=b}}} end}
local blocked=false
core_vehicles={spawnNewVehicle=function(model,o)
  T.check((model=='simple_traffic' or model=='agent_traffic_jp2') and o.config:find('vehicles/'..model..'/',1,true) and o.autoEnterVehicle==false,'no player switch')
  if blocked then return nil end
  local v={id=100+spawned,active=true,p=o.pos,config=o.config}
  spawned=spawned+1
  live[v.id]=v
  function v:getId() return self.id end
  function v:getJBeamFilename() return model end
  function v:getDynDataFieldbyName() return self.token end
  function v:setDynDataFieldbyName(_,_,val) self.token=val end
  function v:getPosition() return self.p end
  function v:getDirectionVector() return vec3(1,0,0) end
  function v:getDirectionVectorUp() return vec3(0,0,1) end
  function v:getVelocity() return self.vel end
  function v:setActive(flag) self.active=flag==1 end
  function v:resetBrokenFlexMesh() end
  function v:reset() self.pendingReset=true end
  function v:setPositionRotation(x,y,z) self.p=vec3(x,y,z) self.pendingReset=true end
  function v:getClusterRotationSlow(node) return quat() end
  function v:setClusterPosRelRot(node,x,y,z,rx,ry,rz,rw)
    assert(node==1 and rw~=nil)
    self.p=vec3(x,y,z)
  end
  function v:setOriginalTransform(x,y,z) self.origin=vec3(x,y,z) end
  function v:physicsStep(dt)
    if self.pendingReset then self.vel=vec3(0,0,0) self.pendingReset=false end
    self.p=self.p+self.vel*dt
  end
  function v:getRefNodeId() return 1 end
  function v:applyClusterVelocityScaleAdd(_,scale,x,y,z)
    assert(scale==0)
    self.writes=(self.writes or 0)+1
    self.vel=vec3(x,y,z)
  end
  function v:setMetallicPaintData(q) self.paints=q end
  function v:queueLuaCommand(cmd) assert(loadstring(cmd)) self.cmd=cmd end
  function v:delete() assert(player~=self.id) live[self.id]=nil end
  return v
end}
local ready=false
local api={collisionReady=function() return ready end}
local opts={physicsCars=1,promoteDist=100,radius=320,ghosts=72}
local stopped=true
local function step(x,dt,others) ph.update(dt or 0.2,{x=x,y=-1.7,z=0,stopped=stopped},others or {},opts,api) end
add(70)
step(0)
T.check(spawned==0,'initial delay')
ph.update(1,{x=0,y=-1.7,z=0,stopped=true},{},opts,api,false)
T.check(spawned==0,'no loading on a denied frame')
blocked=true
step(0,.01)
T.check(#brain.ghosts==1 and ph.count()==0,'failed preload leaves ghost')
blocked=false
step(0,1)
T.check(spawned==0,'failed model cooldown')
step(0,15)
T.check(spawned==1 and not live[100].active and ph.count()==0,'inactive until next pass')
step(0,0.2)
T.check(ph.count()==0,'no physics on unloaded road')
ready=true
step(0,1,{{x=72,y=-1.7,z=0}})
T.check(ph.count()==0,'occupied space rejected')
step(0,1)
local v=live[100]
T.check(v.playerUsable==false,'Tab passes a traffic car by, as the game\'s own')
T.check(ph.count()==1 and #brain.ghosts==0 and v.vel.x==14 and v.paints and v.cmd:find('traffic'),'AI handoff')
T.check(foci.vehicles()[1].kind=='traffic','Earth classifies promoted car as traffic')
step(180)
T.check(ph.count()==1,'no boundary churn')
step(230)
T.check(ph.count()==0 and #brain.ghosts==1 and not v.active and cfg.reserved==0,'return to visual')
T.check(foci.vehicles()[1].kind=='parked','inactive vehicle is not a player')
step(0,4)
T.check(v.active and spawned==1 and ph.count()==1,'reuse pooled car')
ph.parkAll()
T.check(not v.active and ph.count()==0 and cfg.reserved==0,'settings reload parks and releases')
add(70)
step(0,1)
T.check(v.active and ph.count()==1 and spawned==1,'reuse the same vehicle after reload')
add(80)
step(0)
T.check(ph.count()==1 and spawned==1,'physics limit enforced')
player=100
ph.parkAll()
ready=false
step(0)
T.check(v.playerUsable==true,'the player\'s own car now')
T.check(not ph.kind(100) and v.active and v.cmd:find('disabled'),'driving a traffic car releases ownership')
ph.reset(false)
T.check(live[100]==v,'player survives reset')
player=1
ready=true
step(0,2)
step(0)
local other=live[101]
other.token='replacement'
ph.reset(false)
T.check(live[101]==other,'never delete a replacement with the same id')
add(65)
step(0,2)
step(0)
opts.activeLimit=0
step(0,1)
T.check(ph.count()==0 and #brain.ghosts==1,'zero adaptive limit releases physical car')
opts.activeLimit=72
opts.physicsCars=0
step(0,1)
T.check(ph.count()==0 and #brain.ghosts==1,'visual only')
ph.reset(false)
T.check(not live[102] and live[100] and live[101],'cleanup is scoped')
T.check(ph.match(vec3(80,-1.7,12),vec3(1,0,0))==nil,'reject another deck')
-- Replay mixed-model approaches at speed. The only cold load should occur
-- during a full stop. An incompatible, closer car must not evict the pool.
opts.physicsCars=1
stopped=false
for i=1,60 do step(0,0.1) end
T.check(spawned==3 and ph.count()==0,'cold start at speed stays visual')
stopped=true
step(0,0.5)
T.check(spawned==3,'brief stop cannot trigger loading')
step(0,0.6)
step(0)
T.check(spawned==4 and ph.count()==1,'one slot filled while stationary')
local poolCar=live[103]
stopped=false
step(230,0.2)
step(230,90)
T.check(live[103]==poolCar and not poolCar.active,'no idle eviction after 90 seconds')
local otherModel={key='different',config='different',pool={}}
for i=1,9 do add(10+i*4).c=otherModel end
local before=ph.reuses
for i=1,100 do
  step(0,4)
  assert(ph.count()==1 and poolCar.active and spawned==4)
  step(230,0.2)
  assert(ph.count()==0 and not poolCar.active)
end
T.check(ph.reuses-before==100 and spawned==4,'100 handoffs while driving without a cold load')
stopped=true
for i=1,6 do step(50,1) end
T.check(spawned==4 and live[103]==poolCar,'different model cannot evict a full pool while stopped')
ph.reset(false)
T.check(not live[103] and live[100] and live[101],'only owned pool removed on exit')
-- Full capacity without an eligible ghost. Leaving early pauses preloading.
brain.ghosts={}
brain.cfgs={}
for i=1,10 do
  local name='model'..i
  brain.cfgs[i]={key=name,config='vehicles/simple_traffic/'..name..'.pc',pool={}}
end
local notices={}
api.notify=function(msg) notices[#notices+1]=msg end
opts.physicsCars=12
opts.activeLimit=10
local start=spawned
for i=1,8 do step(0,0.25) end
local partial=spawned
T.check(partial>start and partial<start+12,'preloads without nearby ghosts')
stopped=false
for i=1,40 do step(0,0.25) end
T.check(spawned==partial,'moving interrupts preload')
stopped=true
for i=1,36 do step(0,0.25) end
local active,total=ph.count()
T.check(total==12 and active==0 and spawned==start+12,'twelve loaded with zero active')
T.check(#notices==2 and notices[2]:find('12 physical slots'),'ready message once')
local used={}
for id,vv in pairs(live) do
  if ph.kind(id) then
    assert(not vv.active and ph.kind(id)=='parked')
    used[vv.config]=(used[vv.config] or 0)+1
  end
end
for i,c in ipairs(brain.cfgs) do
  T.check(used[c.config]==(i<=2 and 2 or 1),'all ten models before duplicates')
  add(9+i*8).c=c
end
stopped=false
for i=1,15 do step(0) end
active,total=ph.count()
T.check(active==10 and total==12 and #brain.ghosts==0,'ten active and two parked')
add(77).c=brain.cfgs[1]
add(97).c=brain.cfgs[2]
-- First keep the adaptive cap, then let the extra two cars activate.
step(0,0.2)
T.check(ph.count()==10 and spawned==start+12,'adaptive active limit enforced')
opts.activeLimit=12
for i=1,5 do step(0,0.2) end
T.check(ph.count()==12 and spawned==start+12,'two reserves activated while moving')
ph.parkAll()
brain.ghosts={}
opts.activeLimit=72
local function carAt(x)
  for id,vv in pairs(live) do
    if ph.kind(id)=='traffic' and vv.p.x==x then return vv end
  end
end
-- A different vehicle is farthest. Recycle the correct model even though
-- unrelated cars are still parked, without waiting for the old 134 m cutoff.
add(96).c=brain.cfgs[8]
add(86).c=brain.cfgs[7]
step(0)
step(0)
local donor=carAt(86)
local keep=carAt(96)
assert(donor and keep)
step(0,1)
local recycled=ph.recycled
add(24).c=brain.cfgs[7]
step(0)
T.check(ph.recycled==recycled+1 and carAt(24)==donor and carAt(96)==keep,'correct model reused early')
T.check(#brain.ghosts==1 and brain.ghosts[1].x==86 and brain.ghosts[1].c==brain.cfgs[7],'old car continues visually')
add(12).c=brain.cfgs[7]
step(0,2)
T.check(carAt(24)==donor and ph.recycled==recycled+1,'nearby body protected')
keep.p.x=109
step(0,0.2)
T.check(not keep.active,'departing car released before the old buffer')
T.check(spawned==start+12,'zero additional cold loads while driving')
ph.parkAll()
opts.physicsCars=2
step(0)
active,total=ph.count()
T.check(active==0 and total==2,'manual pool shrink')
opts.physicsCars=0
step(0)
active,total=ph.count()
T.check(active==0 and total==0,'zero disables preloading')
ph.reset(false)
local focus={x=0,y=0,z=0,vx=25,vy=0,vz=0}
local ahead={x=73,y=0,z=0,hx=-1,hy=0,v=20}
local parallel={x=25,y=5,z=0,hx=1,hy=0,v=29}
local crossing={x=50,y=-20,z=0,hx=0,hy=1,v=10}
local aheadScore,meeting=ph.priority(focus,ahead)
local sideScore,passing=ph.priority(focus,parallel)
local crossingScore,cross=ph.priority(focus,crossing)
T.check(meeting and cross and not passing and aheadScore<sideScore and crossingScore<sideScore,'intercept before parallel car')
crossing.z=8
local overScore,over=ph.priority(focus,crossing)
T.check(not over and overScore>sideScore,'ignore crossing on another deck')
local city=require('beamngEarth/ghosts/city')
T.check(city.factor(8)==1 and city.factor(17)==1 and city.factor(3)<0.4 and city.factor(nil)==1,'rush hours and night')
T.check(city.weight('van_delivery',{},10)>city.weight('van_delivery',{},1),'daytime deliveries')
T.check(city.weight('pickup_d15',{rules={country='US'}},10)>city.weight('pickup_d15',{rules={country='JP'}},10),'regional vehicle mix')
T.check(not defaults.ghostTrafficLiving and defaults.ghostTrafficParked==20,'independent parking and city defaults')
T.check(settings.validate('ghostTrafficParked',99)==60,'parking cap')
ph.plan(6)
local covered=0
for _,c in ipairs(brain.cfgs) do if c.slots>0 then covered=covered+1 end end
T.check(covered==6,'six unique roster models')
-- Compare a rolling transfer with a simulated late reset. The test vehicle
-- starts every reuse with stale momentum and braking inputs from its last trip.
brain.cfgs={cfg}
cfg.slots=1
opts.physicsCars=1
opts.activeLimit=72
stopped=true
map.objects={}
local function transfer(speed,a,cause)
  ph.parkAll()
  brain.ghosts={}
  local g=add(70)
  g.v,g.a,g.cause=speed,a,cause
  step(0,1.2)
  if ph.count()==0 then step(0,0.2) end
  local car=carAt(70)
  assert(car and car.active)
  return car
end
local rolling=transfer(14,0,'free')
local start=rolling.p.x
local writes=rolling.writes
T.check(rolling.origin.x==start and not rolling.pendingReset,'no delayed reset queued at placement')
T.check(not rolling.cmd:find('ai.reset',1,true) and not rolling.cmd:find('requestMap',1,true),'traffic AI starts once')
T.check(rolling.cmd:find('applyRollingSpeed(14.000)',1,true)~=nil,'wheel target matches body')
for i=1,6 do rolling:physicsStep(1/30) step(0,1/30) end
T.check(math.abs(rolling.p.x-start-2.8)<0.001 and rolling.writes==writes,'rolling immediately at 14 m/s, no double boost')
local spike=transfer(14,0,'free')
local oldLost,oldWrites=ph.roll.lost,spike.writes
spike.vel=vec3(-8205,0,0)
step(0,.02)
spike.vel=vec3(14,0,0)
step(0,.02)
T.check(ph.roll.lost==oldLost and ph.roll.lastForward==14 and spike.writes==oldWrites,'ignore a teleport velocity sample')
local delayed=transfer(19,0,'free')
delayed.pendingReset=true
delayed:physicsStep(0.02)
writes=delayed.writes
step(0,0.02,{{id=delayed.id,x=70,y=-1.7,z=0.215}})
T.check(delayed.vel.x==19 and delayed.writes==writes+1,'one recovery if activation clears motion')
delayed:physicsStep(0.02)
step(0,0.02)
T.check(ph.roll.confirmed==1 and delayed.writes==writes+1,'restored velocity confirmed')
local twice=transfer(10,0,'free')
twice.vel=vec3(0,0,0)
step(0,0.02)
twice.vel=vec3(0,0,0)
step(0,0.02)
T.check(twice.vel.x==0,'retry cannot repeat')
local stoppedCar=transfer(0,-6,'signal')
step(0,0.02)
T.check(stoppedCar.vel.x==0 and not stoppedCar.cmd:find('applyRollingSpeed'),'zero target remains stopped')
local braking=transfer(13,-5,'real')
braking.vel=vec3(0,0,0)
step(0,0.02)
T.check(braking.vel.x==0,'no push while braking')
local blockedCar=transfer(13,0,'free')
blockedCar.vel=vec3(0,0,0)
step(0,0.02,{{id=42,x=78,y=-1.7,z=0}})
T.check(blockedCar.vel.x==0,'obstacle blocks recovery')
local moved=transfer(10,0,'free')
moved.vel=vec3(0,0,0)
moved.p.x=71
step(0,0.02)
T.check(moved.vel.x==0,'no push after collision or teleport')
local damagedCar=transfer(17,0,'free')
map.objects[damagedCar.id]={damage=2100}
damagedCar.vel=vec3(0,0,0)
step(0,0.02)
T.check(damagedCar.vel.x==0,'no push after damage')
ph.parkAll()
T.check(not live[damagedCar.id],'do not reuse wrecked chassis')
local taken=transfer(12,0,'free')
taken.vel=vec3(0,0,0)
player=taken.id
step(0,0.02)
T.check(taken.vel.x==0 and not ph.kind(taken.id),'player takeover cancels correction')
ph.reset(false)
player=1
cfg={key='am5alto36_stock',model='agent_traffic_jp2',pool={},reserved=0,
     config='vehicles/agent_traffic_jp2/am5alto36_stock.pc'}
brain.cfgs={cfg}
ph.plan(1)
local agentCar=transfer(11,0,'free')
T.check(agentCar.config==cfg.config and agentCar.vel.x==11,'Agent physical config and rolling speed')
ph.reset(false)
T.check(not live[agentCar.id],'Agent slot retired on switch')
brain.cfgs={cfg,{model='simple_traffic',weight=3},{model='simple_traffic',weight=4}}
ph.plan(2)
T.check(cfg.slots==1,'mixed pool retains both sources with different weights')
T.done('hybrid traffic')
