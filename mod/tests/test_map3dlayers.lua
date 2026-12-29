-- luajit mod/tests/test_map3dlayers.lua  (map3dlayers.lua: what the 3D map shows, its switches, stations and players)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local L = require('beamngEarth/map3dlayers')
local asked, answers = {}, {}
beamngEarth_finder = {
  send = function(lat, lon, r, kinds, mode) asked[#asked + 1] = { lat = lat, lon = lon, r = r, kinds = table.concat(kinds, ','), mode = mode } return #asked end,
  take = function(id) local a = answers[id] answers[id] = nil return a end,
}
local anchor = { geodeticToEnu = function(_, lat, lon, h) return lon * 1000, lat * 1000, h end }
local base = {
  { id = 'street|A', k = 'street', t = 'A ST' }, { id = 'poi|Cafe', k = 'poi', e = 'food', t = 'Cafe' },
  { id = 'poi|Shell', k = 'poi', e = 'fuel', t = 'Shell' }, { id = 'city|B', k = 'city', t = 'B' },
  { id = 'air:1', k = 'poi', e = 'transit', t = 'DLH1' } }
local now = 0
local function names() now = now + 1 local o = {} for _, r in ipairs(L.rows(base, anchor, now)) do o[#o + 1] = r.t end return table.concat(o, ',') end
T.check(names() == 'A ST,Cafe,Shell,B,DLH1', 'everything on: ' .. names())
L.set({ streets = false }) T.check(names() == 'Cafe,Shell,B,DLH1', 'street names off')
L.set({ streets = true, places = false }) T.check(names() == 'A ST,Shell,B,DLH1', 'places off: aircraft and stations stay: ' .. names())
L.set({ places = true, fuel = false, ev = false }) T.check(names() == 'A ST,Cafe,B,DLH1', 'both station switches off')
L.set({ fuel = 'x', junk = false }) T.check(L.get('fuel') == false and L.get('junk') == nil, 'only true / false, only known names')
L.update(1, 10, 20, 5000, 14) T.check(#asked == 0, 'both off: nothing asked')
L.set({ fuel = true, ev = true })
L.update(2, 10, 20, 5000, 11) T.check(#asked == 0, 'far out: nothing asked')
L.update(3, 10, 20, 90000, 14)
T.check(#asked == 1 and asked[1].r == 25 and asked[1].kinds == 'fuel,ev' and asked[1].mode == 'map', 'asked, at most 25 km')
L.update(3.1, 10, 20, 90000, 14) T.check(#asked == 1, 'one question at a time')
answers[1] = { partial = true, items = { { lat = 10, lon = 20, name = 'Shell', kind = 'fuel' }, { lat = 10.1, lon = 20, kind = 'ev' }, { lat = 'x' } } }
L.update(4, 10, 20, 90000, 14)
local st = L.stations()
T.check(#st == 2 and st[1].e == 'fuel' and st[2].e == 'ev' and st[2].t ~= '' and st[2].t, 'two stations, the unnamed one named: ' .. tostring(st[2].t))
T.check(names() == 'A ST,Cafe,B,DLH1', "not placed yet: not drawn; the labels' own station gone")
for _, r in ipairs(st) do r.x, r.y, r.z = 1, 2, 345 end
T.check(names():find('Shell', 1, true), 'placed: drawn')
L.update(5, 10, 20, 90000, 14) T.check(#asked == 1, 'a partial answer: not at once again')
L.update(6.1, 10, 20, 90000, 14) T.check(#asked == 2, 'after two seconds')
answers[2] = { items = { { lat = 10, lon = 20, name = 'Shell', kind = 'fuel' } } }
L.update(6.2, 10, 20, 90000, 14)
T.check(#L.stations() == 1 and L.stations()[1] == st[1] and st[1].z == 345, 'the one still there keeps its place on the ground')
L.update(60, 10.01, 20, 90000, 14) T.check(#asked == 2, 'complete, moved 1 km of 25: not asked')
L.update(61, 10.1, 20, 90000, 14) T.check(#asked == 3, 'moved 11 km: asked')
-- a switch turned while a question is under way: its answer is not waited for (it had the other kinds)
L.set({ ev = false })
L.update(62, 10.1, 20, 90000, 14)
T.check(#asked == 4 and asked[4].kinds == 'fuel', 'asked again for the kinds left')
L.update(84, 10.1, 20, 90000, 14) L.update(85, 10.1, 20, 90000, 14)
T.check(#asked == 5, 'no answer for 21 s: asked again: ' .. #asked)
answers[5] = { error = 'x' } L.update(86, 10.1, 20, 90000, 14)
T.check(#L.stations() == 1, 'an error keeps what is there')
-- the other players
-- (h is the way they face, in degrees: never a height)
local ground = 1600
be = { getSurfaceHeightBelow = function(_, p) return ground end }
L._others = function() return { { pid = 3, name = 'Ann', lat = 1, lon = 2, h = 270 } } end
T.check(names():find('Ann', 1, true), 'a player shown')
now = now + 1
for _, r in ipairs(L.rows(base, anchor, now)) do if r.t == 'Ann' then T.check(r.k == 'player' and r.x == 2000 and r.z == 1602, 'where they are, on the ground: ' .. r.z) end end
ground = 0
now = now + 1
for _, r in ipairs(L.rows(base, anchor, now)) do if r.t == 'Ann' then T.check(r.z == 1602, 'no ground found this time: the last one') end end
T.check(L.rows(base, anchor, now) == L.rows(base, anchor, now + 0.1), 'the same table within 0.2 s')
L.set({ players = false }) T.check(not names():find('Ann', 1, true), 'players off')
L.reset() T.check(L.stations() == nil and L.get('players') == false, 'a level change: stations gone, switches kept')
-- one kind of station off and none of the other kind here: the labels' own mixed ones do not stand in for it
L.set({ fuel = false, ev = true })
T.check(not names():find('Shell', 1, true), 'gas stations off: none, also before the first answer')
L.update(200, 10, 20, 5000, 14)
answers[#asked] = { items = {} }
L.update(201, 10, 20, 5000, 14)
T.check(not names():find('Shell', 1, true), 'and after an empty one')
L.set({ fuel = true })
T.check(names():find('Shell', 1, true), 'both on, none known: they stand in')
-- an answer that was an error is asked again after a while
L.update(210, 10, 20, 5000, 14)
local n = #asked
answers[n] = { error = 'x' }
L.update(211, 10, 20, 5000, 14); L.update(212, 10, 20, 5000, 14)
T.check(#asked == n, 'an error: not at once')
L.update(222, 10, 20, 5000, 14)
T.check(#asked == n + 1, 'an error: asked again')
beamngEarth_finder = nil
T.check(pcall(L.update, 100, 1, 1, 1000, 15), 'without the finder: nothing')
T.done('test_map3dlayers')
