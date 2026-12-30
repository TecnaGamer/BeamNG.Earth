-- Visual parked traffic uses the server's curb and parking lot rows only.
local M={count=0,departures=0}
local brain=require('beamngEarth/ghosts/brain')
local roads=require('beamngEarth/ghosts/roads')
local parking=require('beamngEarth/parking')
local cars,tiles,blocked={},{},{}
local t,nextScan,nextWork,nextExit,ti,ri,anchor=0,0,0,30,1,1,nil
local min,max,abs=math.min,math.max,math.abs
local function remove(i,gone)
  if not gone then cars[i].obj:delete() end
  table.remove(cars,i)
  M.count=#cars
end
function M.clear(gone)
  for i=#cars,1,-1 do remove(i,gone) end
  tiles,blocked,anchor={}, {},nil
  nextScan,nextWork,nextExit=t,t,t+30
  ti,ri=1,1
end

local function surface(x,y,z)
  local h=be:getSurfaceHeightBelow(vec3(x,y,z+1.1))
  if h and abs(h-z)<0.88 then return h end
end

local function place(tile,row,focus,vehicles,radius,api)
  local x,y,z=row[1],row[2],row[3]
  if not x or not y or not z or not row[4] or row[5]==2 then return end
  local d=(x-focus.x)^2+(y-focus.y)^2
  if d<18^2 or d>radius^2 then return end
  local key=parking.spotKey(row)
  if blocked[key] then return end
  for _,c in ipairs(cars) do
    local dx,dy=c.x-x,c.y-y
    if abs(c.z-z)<3 and abs(dx*c.hx+dy*c.hy)<5.6 and abs(dx*c.hy-dy*c.hx)<2.35 then return end
  end
  for _,v in ipairs(vehicles) do
    if abs(v.z-z)<3 and (v.x-x)^2+(v.y-y)^2<32 then return end
  end
  for _,g in ipairs(brain.ghosts) do
    if abs(g.z-z)<3 and (g.x-x)^2+(g.y-y)^2<12 then return end
  end
  if api.collisionReady and api.collisionReady(x,y,3)==false then return end
  local n=#brain.cfgs
  if n==0 then return end
  local seed=math.floor(x*31+y*17)
  local cfg
  for j=1,n do
    local c=brain.cfgs[(seed+j)%n+1]
    if c.info.length<=(row[7] or 6) and c.info.width<=(row[6] or 2.5)+0.04 then cfg=c break end
  end
  if not cfg then return end
  local h=math.rad(row[4])
  local hx,hy=math.cos(h),math.sin(h)
  local a,b=surface(x+1.4*hx,y+1.4*hy,z),surface(x-1.4*hx,y-1.4*hy,z)
  local c,dz=surface(x+0.78*hy,y-0.78*hx,z),surface(x-0.78*hy,y+0.78*hx,z)
  if not (a and b and c and dz) or abs(a-b)>0.8 or abs(c-dz)>0.35 then return end
  z=(a+b+c+dz)/4
  local obj,paints=brain.parkShape(cfg,x,y,z,hx,hy,(a-b)/2.8,(c-dz)/1.56)
  cars[#cars+1]={x=x,y=y,z=z,hx=hx,hy=hy,tile=tile,key=key,cfg=cfg,obj=obj,paints=paints,lot=row[5]==1}
  M.count=#cars
  return true
end

-- Only pull out on a quiet, matching, straight curb lane, into a vacancy
-- in the moving budget. Never take a vehicle from stock gameplay_parking.
local function depart(focus,vehicles,api)
  for i,c in ipairs(cars) do
    local cfg=c.cfg
    local spare=#cfg.pool-(cfg.reserved or 0)
    local r=(focus.x-c.x)^2+(focus.y-c.y)^2
    if not c.lot and spare>0 and (not cfg.quota or cfg.objs-spare<cfg.quota) and r>42^2 and r<145^2 then
      for _,e in ipairs(roads.edgesNear(c.x,c.y,8)) do
        if e.speed<22 and c.hx*e.dx+c.hy*e.dy>0.97 then
          local a=roads.nodes[e.a]
          local x,y=c.x-a.x,c.y-a.y
          local s=(x*e.dx+y*e.dy)*math.sqrt(1+e.dz^2)
          local lat=x*e.dy-y*e.dx
          local diff=lat-roads.laneLat(e,s,1)
          if s>9 and s<e.len-24 and abs(diff)>1.85 and abs(diff)<4.8 and
             ((diff<0)==roads.left) then
            local px,py,pz=roads.point(e,s,e.lanes[1])
            local clear=abs(pz-c.z)<0.65 and (not api.collisionReady or api.collisionReady(px,py,5)~=false)
            for _,list in ipairs({vehicles,brain.ghosts}) do
              for _,o in ipairs(list) do
                if abs(o.z-pz)<3 and (o.x-px)^2+(o.y-py)^2<32^2 then clear=false break end
              end
            end
            if clear then
              local g=brain.spawnGhost(cfg,e,s,1,0,c.paints)
              if g then
                g.lat,g.blink,g.blinkT,g.leaving=lat,roads.left and 'right' or 'left',3,brain.time+3
                brain.place(g,0,true)
                blocked[c.key]=t+70
                remove(i)
                M.departures=M.departures+1
                return
              end
            end
          end
        end
      end
    end
  end
end

function M.update(dt,focus,vehicles,opts,api,target)
  t=t+dt
  local aid=roads.source and roads.source.anchor
  if anchor~=aid then M.clear(false) anchor=aid end
  if opts.parked==0 or not parking.enabled or
     (gameplay_parking and gameplay_parking.getState and gameplay_parking.getState()) then
    if #cars>0 or #tiles>0 then M.clear(false) end
    return
  end
  if t<nextWork then return end
  nextWork=t+0.08
  local radius=min(260,opts.radius)
  for i=#cars,1,-1 do
    local c=cars[i]
    local occupied=false
    for _,o in ipairs(vehicles) do
      if abs(c.z-o.z)<3 and (c.x-o.x)^2+(c.y-o.y)^2<5.3 then occupied=true break end
    end
    if occupied or not parking.hasAmbientTile(c.tile) or (c.x-focus.x)^2+(c.y-focus.y)^2>(radius+45)^2 or i>opts.parked then remove(i) end
  end
  if opts.living and t>=nextExit and #brain.ghosts<target then
    depart(focus,vehicles,api)
    nextExit=t+(#cars<1 and 6 or 28)
  end
  if #cars>=opts.parked then return end
  if ti>#tiles then
    if t<nextScan then return end
    for k,untilTime in pairs(blocked) do if untilTime<=t then blocked[k]=nil end end
    tiles=parking.ambientTiles(aid,focus.x,focus.y,radius)
    ti,ri,nextScan=1,1,t+2
  end
  -- Bound the work even in a very large parking lot.
  for j=1,16 do
    local tile=tiles[ti]
    if not tile then break end
    local row=tile.rows[ri]
    if not row or not parking.hasAmbientTile(tile) then
      ti,ri=ti+1,1
    else
      ri=ri+1
      if place(tile,row,focus,vehicles,radius,api) then break end
    end
  end
end
return M
