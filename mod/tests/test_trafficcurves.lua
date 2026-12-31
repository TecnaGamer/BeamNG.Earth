-- Follow a real trajectory at several frame rates. No engine assets needed.
local dir=arg[0]:match('^(.*)[/\\]') or '.'
local T=dofile(dir..'/testlib.lua')
local S=dofile(dir..'/stubs.lua')
local sim=require('beamngEarth/ghosts/brain')
local fleet=require('beamngEarth/ghosts/fleet')
local roads=require('beamngEarth/ghosts/roads')
local nav=require('beamngEarth/navgraph')
local focus={x=0,y=0,z=0}
local opts={radius=500,wheels=0,beams=0}
local cam={pos=focus}
be={getSurfaceHeightBelow=function() return 0 end}
math.randomseed(78)
fleet.prepare(sim.cfgs)
while not fleet.fill(sim.cfgs,20,false) do end

local function network(sign,left,offset,lanes)
  local x=offset or 0
  local graph={nodes={a={x-90,0,0,3.5},b={x,0,0,3.5},c={x,sign*80,0,3.5},
    d={x,sign*170,0,3.5}},edges={{'a','b',0,lanes or 1,1,15,1,3.5},
    {'b','c',0,1,1,15,1,3.5},{'c','d',0,1,1,15,1,3.5}},rules={rightHandDrive=left}}
  sim.swapGraph(roads.build(graph,nav,function() end))
  return roads.nodes.a.to.b
end
local function drive(dt,vehicles)
  sim.update(dt,focus,cam,opts,vehicles or {})
end
local function testTurn(sign,left,hz,rebase)
  sim.recycle()
  local dt=1/hz
  local g=sim.spawnGhost(sim.cfgs[1],network(sign,left),8,1,14)
  local peak,minSpeed,errorM,inside,exit=0,100,0,false,false
  local shifted=false
  for i=1,20*hz do
    local fx,fy,x,y,v=g.hx,g.hy,g.x,g.y,g.v
    if rebase and not shifted and g.outArc then
      network(sign,left,15)
      shifted=true
      x=x+15
      T.check(g.outArc and math.abs(g.x-x)<.1 and math.abs(g.y-y)<.1,'retain turn through rebase')
    end
    drive(dt)
    local moved=math.sqrt((g.x-x)^2+(g.y-y)^2)
    errorM=math.max(errorM,math.abs(moved-(v+g.v)*dt*.5))
    local delta=math.deg(math.acos(math.min(1,math.max(-1,fx*g.hx+fy*g.hy))))
    peak=math.max(peak,delta)
    minSpeed=math.min(minSpeed,g.v)
    if g.hx>.25 and g.hx<.85 and sign*g.hy>.25 then inside=true end
    if g.e.a=='b' and g.s>40 then exit=g.v break end
  end
  print(string.format('sign %d left %s %dHz, minimum %.2f, exit %.2f m/s, max heading step %.2f deg, distance error %.3f m',
        sign,tostring(left),hz,minSpeed,exit or 0,peak,errorM))
  T.check(inside and exit and minSpeed>2 and minSpeed<6.5 and exit>minSpeed+3,'slow then accelerate')
  T.check(peak<100/hz+1,'no sudden rotation')
  T.check(errorM<.035,'speed matches travelled distance')
end
for _,hz in ipairs({10,30,60,120}) do
  testTurn(-1,false,hz,false)
  testTurn(1,true,hz,false)
  testTurn(1,false,hz,hz==30)
  testTurn(-1,true,hz,false)
end
sim.recycle()
local g=sim.spawnGhost(sim.cfgs[1],network(1,false),12,1,13)
local signal={action=2}
sim.signals={a={b={signal}}}
for i=1,300 do drive(.05) end
T.check(g.e.a=='a' and g.s<=g.arc.start+.001 and g.v<.1 and g.hx>.99,'wait before the curve on red')
signal.action=0
drive(.05)
T.check(g.v<.1,'wait for driver reaction')
for i=1,130 do drive(.05) end
T.check(g.e.a=='b' and g.v>2,'green releases a turning vehicle')
sim.signals=nil
sim.recycle()
local road=network(-1,false)
local car=sim.spawnGhost(sim.cfgs[1],road,20,1,12)
local cut={{x=car.x+11,y=car.y+3,z=car.z,vx=1,vy=-4}}
drive(.05,cut)
T.check(car.emergency and car.a<=-7,'brake for vehicle cutting into lane')
sim.recycle()
road=network(1,false,0,2)
local inner=sim.spawnGhost(sim.cfgs[1],road,65,2,9)
local outer=sim.spawnGhost(sim.cfgs[2],road,65,1,9)
drive(.05)
T.check(inner.command<outer.command,'yield where two lanes feed one')
sim.recycle()
local net={nodes={},edges={}}
for i=0,12 do
  net.nodes[i]={6*(i-12),0,0,3.5}
  if i>0 then net.edges[i]={i-1,i,0,1,1,15,1,3.5} end
end
net.nodes[13]={0,-30,0,3.5}
net.nodes[14]={0,-100,0,3.5}
net.edges[13]={12,13,0,1,1,15,1,3.5}
net.edges[14]={13,14,0,1,1,15,1,3.5}
sim.swapGraph(roads.build(net,nav,function() end))
local short=sim.spawnGhost(sim.cfgs[1],roads.nodes[0].to[1],1,1,14)
local entrySpeed,shortMin,shortPeak=nil,100,0
for i=1,400 do
  drive(.05)
  shortMin=math.min(shortMin,short.v)
  shortPeak=math.max(shortPeak,math.abs(short.yawRate))
  if not entrySpeed and short.e.a==11 then entrySpeed=short.v end
  if short.e.a==13 then break end
end
print(string.format('short links: entry %.2f minimum %.2f peak yaw %.2f',entrySpeed or 0,shortMin,shortPeak))
T.check(entrySpeed and entrySpeed<6 and shortMin>1 and shortPeak<=1.451 and short.e.a==13,'anticipate sharp turns across short links')
sim.recycle()
road=network(1,false)
road.stop=true
local leader=sim.spawnGhost(sim.cfgs[1],road,48,1,10)
local behind=sim.spawnGhost(sim.cfgs[2],road,26,1,11)
local stopped,second,nearest=0,0,1e6
for i=1,540 do
  drive(.05)
  if leader.v<.2 then stopped=stopped+1 end
  if behind.v<.2 then second=second+1 end
  nearest=math.min(nearest,math.sqrt((leader.x-behind.x)^2+(leader.y-behind.y)^2))
  if behind.e.a=='b' and behind.s>15 then break end
end
print(string.format('stop line: %d and %d frames stopped, closest %.2f m',stopped,second,nearest))
T.check(stopped>=15 and second>=15 and behind.e.a=='b','both cars stop and restart in order')
T.check(nearest>=5,'queued drivers keep clearance')
sim.destroyObjects(false)
T.check(#S.liveOf('TSStatic')==0,'no render leaks')
T.done('traffic curves')
