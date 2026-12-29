local dir=arg[0]:match('^(.*)[/\\]')or'.'
local T=dofile(dir..'/testlib.lua')
local source=dir..'/../beamng_earth/lua/vehicle/extensions/beamngEarth/staticObstacles.lua'
local function fixture(budgeted)
  local n=0
  local p={x=1.55,y=5,z=.2}
  local md={graph={},positions={},radius={}}
  for i=1,12 do md.graph[i]={};md.positions[i]={x=0,y=(i-1)*20,z=0};md.radius[i]=3.1 end
  for i=1,11 do local e={inNode=i,inRadius=3.1,outRadius=3.1,speedLimit=30};md.graph[i][i+1]=e;md.graph[i+1][i]=e end
  local A={mode='manual',routeSpeed=30,speedMode='legal',getEdgeLaneConfig=function()return '-+'end}
  A.setSpeed=function(s)A.routeSpeed=s end;A.setSpeedMode=function(s)A.speedMode=s end
  local obj={getId=function()return 1 end,getFrontPosition=function()return p end,
    getDirectionVector=function()return {x=0,y=1,z=0}end,getDirectionVectorUp=function()return {x=0,y=0,z=1}end,
    getVelocity=function()return {length=function()return 20 end}end,
    getInitialWidth=function()return 2 end,getInitialLength=function()return 5 end,getInitialHeight=function()return 2 end,
    getSurfaceHeightBelow=function()n=n+1;return 0 end,
    castRayStatic=function(_,o,d,length)
      n=n+1
      if d.y>0 and o.y<=80 and o.y+d.y*length>=80 then return (80-o.y)/d.y end
      return length
    end}
  local E=setmetatable({ai=A,obj=obj,mapmgr={mapData=md,findBestRoad=function()return 1,2 end,getObjects=function()return {}end},
    beamngEarth_trafficSignals=false,beamngEarth_oncomingPass=false,extensions=false,
    vec3=function(x,y,z)return {x=x,y=y,z=z}end,HighPerfTimer=budgeted and function()
      return {stopAndReset=function()return .8 end}
    end or false},{__index=_G})
  local M=setfenv(assert(loadfile(source)),E)()
  M.setEnabled(true);M.PROBE_MAX_S=10
  local ids={2,3,4,5,6,7,8,9,10,11,12};M.bindPath(ids,md)
  local function tick()M.updateGFX(.016);return M.status()end
  return M,A,p,md,ids,tick,function()return n end,E
end
local S,A,_,_,_,tick,count=fixture(false)
local expected=tick();local queries=count();local cap=A.routeSpeed
T.check(not expected.probePending and expected.phase=='blocked','synchronous reference completes a full obstruction probe')
local M,B,p,md,ids,step,calls,E=fixture(true)
local status=step();local frames=1
T.check(status.probePending and calls()<=33,'a budgeted frame yields after one batch of native queries')
T.check(B.routeSpeed==30,'an incomplete short probe does not publish a partial lane or speed decision')
while status.probePending and frames<200 do status=step();frames=frames+1 end
T.check(not status.probePending and frames>2,'the complete probe is distributed over several graphics frames')
T.check(calls()==queries,'budgeting preserves the complete ray and surface grid')
T.near(B.routeSpeed,cap,1e-9,'stationary completion matches the synchronous speed ceiling')
T.check(status.phase==expected.phase,'completed obstacle decision matches the synchronous reference')
M,B,p,md,ids,step,calls,E=fixture(true);status=step();p.y=p.y+4
while status.probePending do status=step()end
T.check(B.routeSpeed<cap,'motion during a probe reduces the available braking distance')
M,B,p,md,ids,step,calls,E=fixture(true);step();M.setEnabled(false);local before=calls();step()
T.check(not M.status().probePending and calls()==before,'disabling discards suspended work without more sensing')
M,B,p,md,ids,step,calls,E=fixture(true);step();M.reset();before=calls();step()
T.check(not M.status().probePending and calls()==before,'reset discards suspended work')
M,B,p,md,ids,step,calls,E=fixture(true);step();B.mode='stop';before=calls();step()
T.check(not M.status().probePending and calls()==before,'AI cancellation cannot resume old sensing work')
M,B,p,md,ids,step,calls,E=fixture(true);step();E.mapmgr.mapData={};before=calls();step()
T.check(not M.status().probePending and calls()==before,'replacement maps discard pending work before it can steer')
M,B,p,md,ids,step,calls,E=fixture(true);step();M.bindPath({2,3,4},md,true)
T.check(not M.status().probePending,'a new route discards the previous route snapshot')
M,B,p,md,ids,step,calls,E=fixture(true);M.PROBE_MAX_S=.03;step();step()
T.check(B.routeSpeed==0 and M.status().reason=='probe budget exceeded','a delayed probe brakes within its look-ahead time margin')
M,B,p,md,ids,step,calls,E=fixture(false)
E.obj.getFrontPosition=function()error('position unavailable')end
local ok,row=pcall(step)
T.check(ok and row.phase=='unavailable','snapshot API errors stay inside the protected probe')
M,B,p,md,ids,step,calls,E=fixture(false)
local positions=0
E.obj.getFrontPosition=function()positions=positions+1;if positions>=3 then error('position unavailable at completion')end;return p end
ok,row=pcall(step)
T.check(ok and row.phase=='unavailable','completion API errors stay inside the protected probe')
M,B,p,md,ids,step,calls,E=fixture(true);M.reset()
if jit then jit.off(M.updateGFX,true) end
collectgarbage('collect');collectgarbage('stop')
local memory=collectgarbage('count');local before=calls()
for i=1,10000 do M.updateGFX(.016) end
local allocation=collectgarbage('count')-memory
collectgarbage('restart')
T.check(calls()==before and allocation<1,'an enabled but unbound helper has a plain allocation-free idle return')
-- A slow, already committed passage may finish its long visibility scan
-- across 30 Hz frames without repeatedly braking. Overdue work still stops.
M,B,p,md,ids,step,calls,E=fixture(true);M.PROBE_MAX_S=.03
E.obj.getVelocity=function()return {length=function()return 3 end}end
E.beamngEarth_oncomingPass={SPEED=3,PROBE_MAX_S=.2,active=function()return true end,status=function()return {}end}
for _=1,4 do step()end
T.check(M.status().probePending and B.routeSpeed==30,'a slow committed pass gets a bounded longer scan window')
for _=1,9 do step()end
T.check(B.routeSpeed==0,'the slow-pass extension still stops when its own bounded window expires')
M,B,p,md,ids,step,calls,E=fixture(true);M.PROBE_MAX_S=.03
E.beamngEarth_oncomingPass={SPEED=3,PROBE_MAX_S=.2,active=function()return true end,status=function()return {}end}
step();step()
T.check(B.routeSpeed==0,'an active passing helper cannot extend the deadline at ordinary road speeds')
-- Loading the signal module does not make a cancelled/disabled obstacle
-- controller alternate between 'idle' and 'disabled' and rerun cleanup each frame.
M,B,p,md,ids,step,calls,E=fixture(false);M.reset();M.setEnabled(false)
E.beamngEarth_trafficSignals={stop=function()error('unbound signal sensing ran')end}
local cleanups=0;local disable=M.setEnabled
M.setEnabled=function(on)cleanups=cleanups+1;return disable(on)end
for _=1,1000 do M.updateGFX(.016)end
T.check(cleanups==0,'a disabled unbound helper stays idle without repeating lifecycle cleanup')
-- GitHub #1729: a probe that overruns PROBE_MAX_S on a road the previous
-- finished probe proved clear keeps a braking ceiling inside that proven
-- distance instead of ordering speed 0 (Autodrive sawtoothed 72-96 km/h).
local function clearRoad(E)E.obj.castRayStatic=function(_,o,d,length)return length end end
local function settle(step)
  local s=step();local frames=1
  while s.probePending and frames<400 do s=step();frames=frames+1 end
  return s
end
local function overrun(M,step)
  M.PROBE_MAX_S=.03
  local s=step();local frames=1
  while not(s.probePending and s.reason and s.reason:match('probe'))and frames<400 do s=step();frames=frames+1 end
  return s
end
M,B,p,md,ids,step,calls,E=fixture(true);clearRoad(E)
status=settle(step)
T.check(not status.probePending and status.phase=='idle' and B.routeSpeed==30,'a clear road releases the stock speed policy')
status=overrun(M,step)
T.check(status.probePending and B.routeSpeed>0,'an overrun after a clear probe keeps the car moving')
T.check(status.reason~='probe budget exceeded','an overrun after a clear probe uses its proven distance')
T.check(B.routeSpeed<=20+1e-9,'an overrun never asks for more than the current speed')
p.y=p.y+150;status=step()
T.check(status.probePending and B.routeSpeed==0,'an overrun past the proven distance still stops')
M,B,p,md,ids,step,calls,E=fixture(true)
status=settle(step);local blockedCap=B.routeSpeed
T.check(status.phase=='blocked' and blockedCap>0,'an obstacle ahead gives a finite braking ceiling')
status=overrun(M,step)
T.check(status.probePending and B.routeSpeed>0 and B.routeSpeed<=blockedCap+1e-9,'an overrun before an obstacle keeps that obstacle ceiling')
M,B,p,md,ids,step,calls,E=fixture(true);clearRoad(E)
settle(step);M.reset();M.bindPath(ids,md);status=overrun(M,step)
T.check(B.routeSpeed==0 and status.reason=='probe budget exceeded','reset forgets the proven distance')
M,B,p,md,ids,step,calls,E=fixture(true);clearRoad(E)
settle(step);M.bindPath({2,3,4},md,true);status=overrun(M,step)
T.check(B.routeSpeed==0 and status.reason=='probe budget exceeded','a new route forgets the old route proven distance')
-- a bend driven during the probe that becomes the proof counts at its full length: 40 m out and back is no travel by
-- the chord from the probe's origin to where it finished
local function afterDetour(d)
  local M,B,p,md,ids,step,calls,E=fixture(true);clearRoad(E)
  E.obj.getFrontPosition=function()return {x=p.x,y=p.y,z=p.z}end
  step();p.x=p.x+d;step();p.x=p.x-d
  local s=settle(step);T.check(s.phase=='idle','the probe finishes clear')
  overrun(M,step);p.y=p.y+20;s=step()
  return s.probePending and B.routeSpeed
end
T.check(afterDetour(0)>0,'20 m on, the proven distance still carries the car')
T.check(afterDetour(40)==0,'the way driven during a probe is taken off the distance it proved')
-- the position failing while a proof is kept: the fail-safe stop, never an error out of the frame update
M,B,p,md,ids,step,calls,E=fixture(true)
settle(step);T.check(B.routeSpeed>0,'an obstacle ceiling is active')
E.obj.getFrontPosition=function()error('position unavailable')end
local fine=true
for _=1,40 do local good=pcall(step);fine=fine and good end
T.check(fine,'a failing position read stays inside the helper')
T.check(M.status().phase=='unavailable' and B.routeSpeed==0,'and stops the car like any probe that cannot sense')
-- a proof does not outlive a stop of the AI on a clear (idle) road
M,B,p,md,ids,step,calls,E=fixture(true);clearRoad(E)
settle(step);B.mode='stop';step();B.mode='manual';status=overrun(M,step)
T.check(B.routeSpeed==0 and status.reason=='probe budget exceeded','stopping the AI forgets the proven distance')
T.done('obstacle probe frame budget')
