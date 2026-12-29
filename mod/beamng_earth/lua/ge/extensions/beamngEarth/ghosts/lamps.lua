-- One shadow-free dipped beam per selected car. Night and wheel detail
-- share a nearest-first list prepared by the simulation.
local M = {n=0}
local beams = {}
local function add()
  local lamp=createObject('SpotLight')
  lamp.canSave=false
  for k,v in pairs({range='31',innerAngle='19',outerAngle='55',brightness='1.4',
      color='1 0.93 0.8 1',castShadows='false',isEnabled='false'}) do
    lamp:setField(k,0,v)
  end
  lamp:registerObject('')
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(lamp) end
  return lamp
end

function M.update(candidates,count,work)
  local used=math.min(#candidates,count,#beams+(work==false and 0 or 1))
  for i=1,used do
    local car=candidates[i]
    local light=beams[i] or add()
    beams[i]=light
    local q=quatFromDir(vec3(car.hx,car.hy,car.pitch-.075):normalized(),vec3(0,0,1))
    local d=car.c.info.length/2+.05
    light:setPosRot(car.x+d*car.hx,car.y+d*car.hy,car.z+d*car.pitch+.67,q.x,q.y,q.z,q.w)
    if i>M.n then light:setField('isEnabled',0,'true') end
  end
  for i=used+1,M.n do beams[i]:setField('isEnabled',0,'false') end
  M.n=used
end

function M.release()
  for _,light in ipairs(beams) do light:delete() end
  beams,M.n={},0
end

function M.clear() beams,M.n={},0 end
return M
