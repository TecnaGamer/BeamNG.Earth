-- Only local stock shapes with a complete validated manifest may replace
-- Earth silhouettes. All file paths below are intercepted by the fake VFS.
local dir=arg[0]:match('^(.*)[/\\]') or '.'
local T=dofile(dir..'/testlib.lua')
local S=dofile(dir..'/stubs.lua')
local fleet=require('beamngEarth/ghosts/fleet')
local cache='/temp/beamngEarth/shapes/ambient_stock/'
local selected='sunburst2_sedan_base'
local missing
local spec={length=4.43,width=1.9,F={1.28,.31},R={-1.25,.31}}
local metadata={recipe=2,cars={[selected]=spec}}
jsonReadFile=function(path) assert(path==cache..'fleet.json') return metadata end
function FS:fileExists(path)
  assert(not path:find('%.%.'))
  return path~=missing
end
local function prepare()
  local list={}
  assert(fleet.prepare(list))
  return list
end
local list=prepare()
local cfg=list[1]
T.check(fleet.nativeCount==1 and cfg.style==cache..selected..'.cdae','native stock shape')
T.check(list[2].style:find('compact.dae',1,true),'per-model fallback')
T.check(cfg.config=='vehicles/simple_traffic/'..selected..'.pc','physical and visual configurations agree')
while not fleet.fill(list,8,false,1) do end
T.check(#cfg.details==1,'warm wheel detail before driving')
local g={c=cfg,obj=cfg.pool[1],x=6,y=4,z=2,odo=1}
g.paints=fleet.paint(g.obj)
local f,u=vec3(0,1,0),vec3(0,0,1)
fleet.wheels(g,1,f,u)
fleet.trim(1,false)
local pieces=cfg.details[1]
T.check(g.obj.hidden and not pieces[1].hidden and not pieces[2].hidden,'hide the complete shape during wheel detail')
T.check(math.abs(pieces[2].pos.y-5.28)<1e-6 and math.abs(pieces[3].pos.z-2.31)<1e-6,'axle offsets')
g.x=g.x+1
fleet.wheels(g,1,f,u,false)
fleet.trim(1,false)
T.check(pieces[1].pos.x==g.x and not pieces[1].hidden,'existing wheel set moves on a deferred frame')
fleet.trim(0,false)
T.check(not g.obj.hidden and pieces[1].hidden,'return to combined mesh')
fleet.wheels(g,1,f,u)
fleet.detach(g,false)
T.check(#cfg.details==1 and pieces[2].hidden and not g.obj.hidden,'reuse and immediate release on promotion')
local parked=fleet.parkShape(cfg,0,0,0,1,0,0,0)
T.check(parked.fields.shapeName==cfg.style,'parked car uses matching static stock mesh')
parked:delete()
fleet.release(list,false)
for _,c in ipairs(list) do for _,o in ipairs(c.pool) do o:delete() end end
T.check(#S.liveOf('TSStatic')==0,'no scene object leaks')
missing=cache..selected..'_R.cdae'
T.check(not prepare()[1].native,'missing axle')
missing=nil
metadata.recipe=1
T.check(not prepare()[1].native,'wrong recipe')
metadata.recipe=2
spec.F[1]=10000
T.check(not prepare()[1].native,'invalid dimensions')
jsonReadFile=function() error('malformed file') end
T.check(not prepare()[1].native,'invalid JSON')
T.done('stock vehicle visuals')
