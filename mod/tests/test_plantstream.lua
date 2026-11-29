-- Power plant geotiles: rows placed exactly, the kit / stand-ins / lights made by distance within the budget, the
-- plume sources handed on per tile, nothing held after a drop or a reset, and nothing done while nothing is held.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local geodesy = require('beamngEarth/geodesy')
local geo = require('beamngEarth/geotile')
local ps = require('beamngEarth/plantstream')

-- a plumes stand-in that records what it is given
local got = {}
ps.plumes = {
  setSources = function(owner, list) got[owner] = list end,
  dropOwner = function(owner) got[owner] = nil end,
}
local dirty = 0
ps.onCollide = function() dirty = dirty + 1 end

local lat, lon = 53.737, -0.997
local gx, gy = geo.tileOf(lat, lon, 11)
local key = geo.key(gx, gy, 11)
local clat, clon = geo.centre(11, gx, gy)
local src = geo.frameOf({ frame = { clat, clon } })
local a = geodesy.newAnchor(lat, lon)
local row = { id = 'pp:1:2', name = 'Test Station', fuel = 'C', mw = 2000, closed = false, x = 100, y = 200, z = 5,
  sources = { { id = 'osm:w1', kind = 'tower', x = 110, y = 210, z = 120, r = 30 } },
  solids = { { shape = 'tower', x = 100, y = 200, z = 5, yaw = 30, sx = 1, sy = 1, sz = 1 },
             { shape = 'hall', x = 140, y = 200, z = 5, yaw = 30, sx = 1, sy = 1, sz = 1 },
             { shape = '../../evil', x = 1, y = 1, z = 1 } },
  lights = { { 110, 210, 155 } },
  stands = { { id = 'osm:w2', kind = 'stack', x = 90, y = 190, z = 5, h = 200, r = 9.5 } } }
local msg = { key = key, frame = { clat, clon }, pivot = 5, data = { sid = 's1', plants = { row } } }

T.check(not ps.active(), 'nothing held: inactive (core calls no update)')
T.check(ps.onTile(msg, a, 's1'), 'tile taken')
T.check(ps.active(), 'a plant held: active')
local list = got['plants:' .. key]
T.check(list and #list == 1 and list[1].id == 'osm:w1' and list[1].fuel == 'C', 'its plume source handed on')
local x, y, z = geo.worldMap(src, a, 110, 210, 120)
T.near(list[1].x, x, 1e-3, 'source x placed')
T.near(list[1].y, y, 1e-3, 'source y placed')
T.near(list[1].z, z, 1e-3, 'source z placed')
T.check(row.x == 100 and row.sources[1].x == 110, 'the tile rows are never changed')

-- pure helpers
T.check(ps.shapeOf('tower', false):match('/bne_pp_tower%.dae$') ~= nil, 'kit shape path')
T.check(ps.shapeOf('tower', true):match('/bne_pp_tower_old%.dae$') ~= nil, 'a closed plant: the weathered look')
local q = ps.standPiece({ kind = 'stack', x = 0, y = 0, z = 0, h = 100, r = 4.75 })
T.near(q.sz, 0.5, 1e-9, 'stand-in height scale')
T.near(q.sx, 0.5, 1e-9, 'stand-in width scale')
T.check(ps.isNight(0.5) and not ps.isNight(0.0) and not ps.isNight(nil), 'night by the time of day')

-- far (beyond the kit's distance): nothing made
local px, py = geo.worldMap(src, a, 100, 200, 5)
ps.update(100, px + 50000, py)
T.check(ps.status().kitObjects == 0 and ps.status().standIns == 0, 'beyond every distance: no object')
-- near: the kit within the budget, never the malformed shape
ps.PER_CHECK = 1
ps.update(200, px + 100, py)
T.check(ps.status().kitObjects == 1, 'one object per check at a budget of 1')
ps.update(200.1, px + 100, py)
T.check(ps.status().kitObjects == 1, 'no second check within CHECK_S')
ps.PER_CHECK = 10
ps.update(201, px + 100, py)
T.check(ps.status().kitObjects == 2, 'the rest of the kit (the malformed shape left out)')
for _, o in ipairs(S.liveOf('TSStatic')) do
  T.check(not o.fields.shapeName:find('evil', 1, true), 'no path outside the kit folder')
end
T.check(dirty >= 1, 'solid near: the collision rebuild asked for')
T.check(ps.status().standIns == 0, 'a stand-in is not drawn near (the building tiles draw the real one)')
-- mid distance: the stand-in, not the kit's collision
ps.update(202, px + 8000, py)
T.check(ps.status().standIns == 1, 'a stand-in past the building tiles')

-- a rebase: the same objects, moved to the new anchor's places
local made = ps.made
local b = geodesy.newAnchor(lat + 0.05, lon + 0.05)
ps.reanchor(b)
T.check(ps.made == made and ps.status().kitObjects == 2 and ps.status().standIns == 1, 'rebase: moved, not made again')
local bx, by = geo.worldMap(src, b, 100, 200, 5)
local moved = false
for _, o in ipairs(S.liveOf('TSStatic')) do
  if o.fields.shapeName:find('bne_pp_tower.dae', 1, true) and math.abs(o.pos.x - bx) < 1e-3 and math.abs(o.pos.y - by) < 1e-3 then
    moved = true
  end
end
T.check(moved, 'the kit tower at its new place')

-- drop and reset
ps.onDrop({ key = key })
T.check(not ps.active() and got['plants:' .. key] == nil, 'dropped: inactive, its plume sources gone')
T.check(#S.liveOf('TSStatic') == 0, 'every object deleted')
T.check(not ps.onTile(msg, a, 's2'), 'another session: refused')
ps.onTile(msg, a, 's1')
ps.reset()
T.check(not ps.active() and ps.status().plants == 0, 'reset: nothing held')
T.done()
