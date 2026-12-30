-- Check engine call counts, not wall-clock timings. No game files required.
local dir=arg[0]:match('^(.*)[/\\]') or '.'
local T=dofile(dir..'/testlib.lua')
local S=dofile(dir..'/stubs.lua')
local sim=require('beamngEarth/ghosts/brain')
local fleet=require('beamngEarth/ghosts/fleet')
local lamps=require('beamngEarth/ghosts/lamps')
local roads=require('beamngEarth/ghosts/roads')
local nav=require('beamngEarth/navgraph')
math.randomseed(800)
be={getSurfaceHeightBelow=function() return 0 end}
local focus={x=0,y=0,z=0}
local cam={pos=focus,fwd=vec3(1,0,0)}
local opts={radius=500,wheels=0,beams=0}
local graph={nodes={},edges={}}
for i=0,201 do
  graph.nodes[i]={i*3-300,0,0,3.5}
  if i>0 then graph.edges[i]={i-1,i,0,1,1,12,1,3.5} end
end
sim.swapGraph(roads.build(graph,nav,function() end))
fleet.prepare(sim.cfgs)
while not fleet.fill(sim.cfgs,200,false,0) do end
for i=1,200 do
  local c=sim.cfgs[1+(i-1)%#sim.cfgs]
  sim.spawnGhost(c,roads.nodes[i-1].to[i],1,1,5)
end
local function tick()
  sim.update(1/60,focus,cam,opts,{})
end
local before=S.calls.setPosRot
local oldSort=table.sort
table.sort=function() error('unexpected full sort in the driving loop') end
local distant=sim.ghosts[190]
for i=1,3 do
  local old=distant.obj.pos.x
  tick()
  T.check(distant.obj.pos.x~=old,'visible distant vehicle moves each frame')
end
table.sort=oldSort
local writes=S.calls.setPosRot-before
T.check(#sim.ghosts==200 and writes>=450 and writes<500,'only distant cars behind the camera stagger writes')
for _,g in ipairs(sim.ghosts) do
  T.check(g.s>1 and g.drawX~=nil,'all cars advance even when skipping their visual write')
end
cam.fwd=vec3(-1,0,0)
tick()
T.check(sim.ghosts[1].obj.pos.x==sim.ghosts[1].x,'turning the camera refreshes the newly visible side')
sim.night=true
opts.beams=6
local ranked
local original=lamps.update
lamps.update=function(list) ranked=list end
tick()
T.check(#ranked==6,'only the requested nearest six are retained')
for i,g in ipairs(ranked) do
  T.check(g.range<110 and (i==1 or g.range>=ranked[i-1].range),'nearest in order')
end
local first=ranked[1]
for i,g in ipairs(sim.ghosts) do
  if g==first then sim.removeGhost(i) break end
end
tick()
T.check(#ranked==5 and not first.detailed,'promotion cannot leave a stale detail reference')
for i=1,7 do tick() end
T.check(#ranked==6,'replacement appears on the next detail pass')
opts.beams=0
tick()
T.check(#ranked==0,'no ranking with detail off')
lamps.update=original
sim.destroyObjects(false)
T.check(#S.liveOf('TSStatic')==0,'no leaked static cars')
T.done('hybrid traffic budget')
