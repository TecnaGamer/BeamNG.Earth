-- Lane-to-lane paths. Road progress remains available to the queue and
-- physics code. The actual travel distance follows the curve, including
-- the longer outside turn and the shorter inside one.
local roads=require('beamngEarth/ghosts/roads')
local M={}
local min,max,sqrt,abs=math.min,math.max,math.sqrt,math.abs
local steps=16

local function sample(c,t)
  local u=1-t
  local a,b,d,e=u*u*u,3*u*u*t,3*u*t*t,t*t*t
  local x=a*c.x0+b*c.x1+d*c.x2+e*c.x3
  local y=a*c.y0+b*c.y1+d*c.y2+e*c.y3
  local z=a*c.z0+b*c.z1+d*c.z2+e*c.z3
  local fx=u*u*(c.x1-c.x0)+2*u*t*(c.x2-c.x1)+t*t*(c.x3-c.x2)
  local fy=u*u*(c.y1-c.y0)+2*u*t*(c.y2-c.y1)+t*t*(c.y3-c.y2)
  local mag=max(1e-6,sqrt(fx*fx+fy*fy))
  return x,y,z,fx/mag,fy/mag
end

function M.plan(link,nextLink,lane)
  if not nextLink then return end
  -- A snapshot is immutable. Cars on the same lane can share its length
  -- table and curvature estimate until the next graph installation.
  local plans=link.plans
  if not plans then plans={} link.plans=plans end
  local byLane=plans[nextLink]
  if not byLane then byLane={} plans[nextLink]=byLane end
  if byLane[lane]~=nil then return byLane[lane] or nil end
  byLane[lane]=false
  local nextLane=min(lane,#nextLink.lanes)
  local dot=link.dx*nextLink.dx+link.dy*nextLink.dy
  local shift=abs(roads.laneLat(link,link.len,lane)-roads.laneLat(nextLink,0,nextLane))
  if dot>.9998 and shift<.06 then return end
  -- Leave room for a second curve at the other end of a short link.
  local trim=min(16,6+link.finish.r+min(4,shift))
  local entry=min(trim,link.len*.46)
  local exit=min(trim,nextLink.len*.46)
  local c={entry=entry,exit=exit,start=link.len-entry,from=link.a,lane=lane,dist={0}}
  c.x0,c.y0,c.z0=roads.point(link,c.start,link.lanes[lane])
  c.x3,c.y3,c.z3=roads.point(nextLink,exit,nextLink.lanes[nextLane])
  local dx,dy=c.x3-c.x0,c.y3-c.y0
  local chord=sqrt(dx*dx+dy*dy)
  if chord<.12 then return end
  -- Circular-arc control distance, falling back to a straight transition
  -- for a lane reduction. Entry and exit tangents agree with the road.
  local cosine=sqrt(max(0,(1+dot)*.5))
  local handle=chord*2/(3*(1+cosine))
  c.x1,c.y1,c.z1=c.x0+link.dx*handle,c.y0+link.dy*handle,c.z0+link.dz*handle
  c.x2,c.y2,c.z2=c.x3-nextLink.dx*handle,c.y3-nextLink.dy*handle,c.z3-nextLink.dz*handle
  local x,y,z,hx,hy=c.x0,c.y0,c.z0,link.dx,link.dy
  local length,curvature=0,0
  for i=1,steps do
    local px,py,pz,tx,ty=sample(c,i/steps)
    local d=sqrt((px-x)^2+(py-y)^2+(pz-z)^2)
    curvature=max(curvature,sqrt((tx-hx)^2+(ty-hy)^2)/max(.01,d))
    length=length+d
    c.dist[i+1]=length
    x,y,z,hx,hy=px,py,pz,tx,ty
  end
  c.half=length/2
  c.speed=max(2.2,min(link.speed,nextLink.speed,sqrt(2.35/max(curvature,.001))))
  byLane[lane]=c
  return c
end

function M.position(g)
  local c,dist
  if g.outArc then
    c=g.outArc
    dist=c.half*(1+g.s/c.exit)
  elseif g.arc and g.s>=g.arc.start then
    c=g.arc
    dist=c.half*(g.s-c.start)/c.entry
  else
    local e=g.e
    local x,y,z=roads.point(e,g.s,e.lanes[g.lane])
    return x,y,z,e.dx,e.dy
  end
  local lo,hi=1,steps+1
  while hi-lo>1 do
    local mid=math.floor((lo+hi)/2)
    if c.dist[mid]<=dist then lo=mid else hi=mid end
  end
  local t=(lo-1+(dist-c.dist[lo])/max(1e-8,c.dist[hi]-c.dist[lo]))/steps
  return sample(c,min(1,max(0,t)))
end

-- Consume exactly ds metres, carrying the residual across section boundaries.
function M.advance(g,ds,enter)
  while ds>0 do
    local finish,scale=g.e.len,1
    if g.outArc then
      finish,scale=g.outArc.exit,g.outArc.half/g.outArc.exit
    elseif g.arc then
      if g.s<g.arc.start then finish=g.arc.start else scale=g.arc.half/g.arc.entry end
    end
    local left=max(0,(finish-g.s)*scale)
    if ds<left then g.s=g.s+ds/scale return end
    ds,g.s=ds-left,finish
    if g.outArc then
      g.outArc=nil
    elseif finish==g.e.len then
      if not g.turn then return end
      local previous=g.arc
      enter(g,g.turn,0,g.lane)
      g.outArc=previous
    end
  end
end
return M
