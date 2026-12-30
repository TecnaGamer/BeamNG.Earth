-- luajit mod/tests/test_railplace.lua
-- railplace.lua: where "Put on the rails" sets a train: the nearest free, straight track, its wheels over the rails, what is
-- coupled to it behind it, again the next track, a new car behind the last one; and roads.putOnRails on the vehicles.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
for _, m in ipairs({ 'trees', 'nightlights', 'parking', 'gasstations', 'pumpjacks', 'windturbines', 'ambience' }) do
  package.loaded['beamngEarth/' .. m] = setmetatable({ MATERIAL_FILES = {} }, { __index = function() return function() end end })
end
local P = require('beamngEarth/railplace')
local R = require('beamngEarth/railparts')
local geodesy = require('beamngEarth/geodesy')

local function line(f, x0, x1, step, z)
  local out = {}
  for x = x0, x1, step or 10 do out[#out + 1] = x; out[#out + 1] = f(x); out[#out + 1] = z and z(x) or 10 end
  return out
end
local function flat(y) return function() return y end end
local function track(l, g) return { g = g or 1.435, l = l } end
local function place() return function(x, y, z) return x + 1000, y, z end, 'here' end
-- a car of a length: its position 2 m behind its middle and 0.05 to the left of it, 1 m up; two bogies
local function car(id, long)
  local h = long / 2
  local wheels = {}
  for _, s in ipairs({ h - 4, h - 1.5, -h + 1.5, -h + 4 }) do
    wheels[#wheels + 1], wheels[#wheels + 2] = { s + 2, 0.05 - 0.75 }, { s + 2, 0.05 + 0.75 }
  end
  return { id = id, body = { 2 - h, 2 + h }, mid = 0.3, low = -1, wheels = wheels, pos = { 0, 0, 0 },
    f = { 1, 0, 0 }, r = { 0, -1, 0 }, u = { 0, 0, 1 } }
end
-- where the middle of a placed car's wheels is
local function middle(c, along)
  local q = {}
  for i = 1, 3 do q[i] = c.pos[i] + c.f[i] * along + c.r[i] * 0.05 + c.u[i] * -1 end
  return q
end
local function near(a, b, eps) return math.abs(a - b) <= (eps or 0.01) end
local function tiles(...)
  P.clear()
  for i, t in ipairs({ ... }) do P.add(i, {}, t) end
end
local function at(x, y) return { x + 1000, y, 11 } end

-- one straight track: beside it, then on it, pointing as the car does
tiles({ tracks = { track(line(flat(0), -150, 150)) } })
T.check(P.any() and P._tiles()[1].t.railPos == nil, 'taken')
local got = P.press({ car(1, 20) }, {}, at(0, 8), { 1, 0.2, 0 }, {}, place)
T.check(got and #got.cars == 1 and near(got.gauge, 1.435), 'placed')
local c = got.cars[1]
local q = middle(c, 2)
T.check(near(q[2], 0) and near(q[3], 10 + P.DROP_M), 'its wheels\' middle over the track\'s, its lowest part just over the rails')
T.check(near(c.pos[1], 1000, 1) and c.f[1] > 0.999, 'as near as can be, the way it pointed')
got = P.press({ car(2, 20) }, {}, at(0, 8), { -1, 0.2, 0 }, {}, place)
T.check(got.cars[1].f[1] < -0.999 and near(middle(got.cars[1], 2)[2], 0), 'and the other way round')
T.check(P.press({ car(3, 20) }, {}, at(0, 400), { 1, 0, 0 }, {}, place) == nil, 'no track near: nothing')
T.check(P.press({ car(4, 320) }, {}, at(0, 5), { 1, 0, 0 }, {}, place) == nil, 'a train longer than the track: nothing')

-- the turn takes the car's axes to the track's
local tilted = car(5, 20)
local s, k = math.sin(0.6), math.cos(0.6)
tilted.f, tilted.r, tilted.u = { 0, 1, 0 }, { k, 0, -s }, { s, 0, k }
got = P.press({ tilted }, {}, at(0, 8), tilted.f, {}, place)
local xf = geodesy.transformOf(P.turn(tilted, got.cars[1]), { 0, 0, 0 })
for _, a in ipairs({ 'f', 'r', 'u' }) do
  local x, y, z = xf:apply(tilted[a][1], tilted[a][2], tilted[a][3])
  local to = got.cars[1][a]
  T.check(near(x, to[1], 1e-6) and near(y, to[2], 1e-6) and near(z, to[3], 1e-6), 'turned: ' .. a)
end
T.check(near(got.cars[1].u[3], 1, 1e-6), 'upright')

-- a grade, an end, a switch, a crossing, a vehicle in the way
tiles({ tracks = { track(line(flat(0), -150, 150, 10, function(x) return 10 + 0.03 * x end)) } })
got = P.press({ car(6, 20) }, {}, at(50, 3), { 1, 0, 0 }, {}, place)
T.check(near(got.cars[1].f[3], 0.03, 1e-3) and near(middle(got.cars[1], 2)[3], 10 + 0.03 * (middle(got.cars[1], 2)[1] - 1000) + 0.03, 0.01),
  'on a slope: along it')
tiles({ tracks = { track(line(flat(0), 0, 100)) } })
got = P.press({ car(7, 20) }, {}, at(0, 3), { 1, 0, 0 }, {}, place)
T.check(got.cars[1].pos[1] - 1000 - 8 >= P.END_M - 1e-6, 'clear of the track\'s end')
tiles({ tracks = { track(line(flat(0), -150, 150)), track(line(flat(4.5), -150, 150)) },
  junctions = { { c = { 0, 0, 10 }, r = 12 }, {} } })
got = P.press({ car(8, 20) }, {}, at(0, 1), { 1, 0, 0 }, {}, place)
T.check(near(middle(got.cars[1], 2)[2], 4.5), 'a switch: not in it, but beside it on the next track')
tiles({ tracks = { track(line(flat(0), -150, 150)) }, xc = { { 0, 0, 10, 6 } } })
got = P.press({ car(9, 20) }, {}, at(0, 1), { 1, 0, 0 }, {}, place)
local x = got.cars[1].pos[1] - 1000
T.check(x + 12 <= -8 + 1e-6 or x - 8 >= 8 - 1e-6, 'not on a level crossing')
tiles({ tracks = { track(line(flat(0), -150, 150)), track(line(flat(4), -150, 150)) } })
local other = { id = 90, x = 1000, y = 0, z = 12, dx = 1, dy = 0, long = 10, wide = 1.5 }
got = P.press({ car(10, 20) }, {}, at(0, 1), { 1, 0, 0 }, { other }, place)
T.check(near(middle(got.cars[1], 2)[2], 4), 'a train on the first track: the next, free one')

-- pressed again: the next track, and round
tiles({ tracks = { track(line(flat(0), -150, 150)), track(line(flat(4.5), -150, 150)), track(line(flat(-20), -150, 150), 0.76) } })
local ys, now = {}, at(0, 1)
for i = 1, 4 do
  got = P.press({ car(11, 20) }, {}, now, { 1, 0, 0 }, {}, place)
  now, ys[i] = got.cars[1].pos, middle(got.cars[1], 2)[2]
end
T.check(near(ys[1], 0) and near(ys[2], 4.5) and near(ys[3], -20) and near(ys[4], 0), 'again: the next track, then from the first')
got = P.press({ car(11, 20) }, {}, at(100, 1), { 1, 0, 0 }, {}, place)
T.check(near(middle(got.cars[1], 2)[2], 0), 'driven on: the nearest again')

-- the next car right behind the last one, though another track is nearer
local loco = { id = 11, x = 1100, y = 0, z = 12, dx = 1, dy = 0, long = 10, wide = 1.5 }
got = P.press({ car(12, 14) }, {}, at(80, 4), { 1, 0, 0 }, { loco }, place)
local ends = { got.cars[1].pos[1] - 1000 + 2 - 7, got.cars[1].pos[1] - 1000 + 2 + 7 }
T.check(near(middle(got.cars[1], 2)[2], 0), 'on the last one\'s track')
local gap = math.min(math.abs(ends[1] - 110), math.abs(90 - ends[2]))
T.check(gap >= P.GAP_M - 1e-6 and gap < 3, 'right at its end: ' .. gap)

-- a coupled train, one car the other way round: in one row, couplings together
local a, b, e = car(20, 20), car(21, 14), car(22, 14)
-- (a's rear to b's rear, b's front to e's front)
local joints = { { a = 1, b = 2, sa = 2 - 10.3, sb = 2 - 7.3 }, { a = 2, b = 3, sa = 2 + 7.3, sb = 2 + 7.3 } }
got = P.press({ a, b, e }, joints, at(0, 1), { 1, 0, 0 }, {}, place)
T.check(#got.cars == 3 and got.cars[2].f[1] < -0.999 and got.cars[3].f[1] > 0.999, 'each the way it hangs')
local function hook(car_, s_) return car_.pos[1] + car_.f[1] * s_ end
T.check(near(hook(got.cars[1], joints[1].sa), hook(got.cars[2], joints[1].sb)) and near(hook(got.cars[2], joints[2].sa), hook(got.cars[3], joints[2].sb)),
  'their couplings meet')
T.check(hook(got.cars[2], 0) < hook(got.cars[1], 0) and hook(got.cars[3], 0) < hook(got.cars[2], 0), 'behind the first')
for i = 1, 3 do T.check(near(middle(got.cars[i], 2)[2], 0), 'on the track: ' .. i) end

-- bends: the straight beside one; on a wide bend the bogies' middles on the track
local rad = 180
local function bend(x_) return x_ < 0 and 0 or rad - math.sqrt(math.max(rad * rad - x_ * x_, 0)) end
tiles({ tracks = { track(line(bend, -100, 150, 2)) } })
got = P.press({ car(30, 24) }, {}, at(60, bend(60)), { 1, 0.3, 0 }, {}, place)
T.check(got.off <= P.FIT_M and got.cars[1].pos[1] - 1000 < 12, 'a sharp bend: on the straight before it')
rad = 900
tiles({ tracks = { track(line(bend, 0, 200, 2)) } })
got = P.press({ car(31, 24) }, {}, at(100, bend(100)), { 1, 0.1, 0 }, {}, place)
T.check(got.off <= P.FIT_M, 'a wide bend: near enough')
for _, m in ipairs({ 2 + 12 - 2.75, 2 - 12 + 2.75 }) do
  local p = middle(got.cars[1], m)
  T.check(near(p[2], bend(p[1] - 1000), 0.01), 'a bogie over the track')
end
rad = 150
tiles({ tracks = { track(line(bend, 0, 120, 1)) } })
got = P.press({ car(32, 24) }, {}, at(50, bend(50)), { 1, 0.1, 0 }, {}, place)
T.check(got and got.off > P.FIT_M and got.off < 0.2, 'only a sharp bend: the best there is')

-- a track over the tiles' edges, its lines meeting or running over one another, one the other way round
local function turned(l) local o = {} for i = #l - 2, 1, -3 do o[#o + 1] = l[i]; o[#o + 1] = l[i + 1]; o[#o + 1] = l[i + 2] end return o end
tiles({ tracks = { track(line(flat(0), -40, 0)) } }, { tracks = { track(turned(line(flat(0), 0.4, 40.4))) } },
  { tracks = { track(line(flat(0), 35, 80, 5)) } })
got = P.press({ car(40, 90) }, {}, at(20, 1), { 1, 0, 0 }, {}, place)
T.check(got and near(middle(got.cars[1], 2)[2], 0) and got.cars[1].pos[1] - 1000 > 5, 'a long train over three tiles')
P.drop(2)
T.check(P.press({ car(41, 90) }, {}, at(20, 1), { 1, 0, 0 }, {}, place) == nil, '... not with one of them gone')

-- no wheels known (a prop): by its body
local bare = car(50, 10)
bare.wheels, bare.mid = {}, 0.2
tiles({ tracks = { track(line(flat(0), -150, 150)) } })
got = P.press({ bare }, {}, at(0, 1), { 1, 0, 0 }, {}, place)
T.check(near(got.cars[1].pos[2] + got.cars[1].r[2] * 0.2, 0), 'its body\'s middle')

-- a press that finds nothing, and the next ones
tiles({ tracks = { track(line(flat(0), -50, 50)) } })
got = P.press({ car(80, 20) }, {}, at(0, 1), { 1, 0, 0 }, {}, place)
local wall = { id = 91, x = 1000, y = 0, z = 12, dx = 1, dy = 0, long = 45, wide = 1.5 }
T.check(got and P.press({ car(80, 20) }, {}, got.cars[1].pos, { 1, 0, 0 }, { wall }, place) == nil, 'all taken: nothing')
T.check(P.press({ car(80, 20) }, {}, got.cars[1].pos, { 1, 0, 0 }, { wall }, place) == nil, '... again')
T.check(P.press({ car(80, 20) }, {}, got.cars[1].pos, { 1, 0, 0 }, {}, place) ~= nil, '... and free again: placed')

-- outside a station: the sidings that leave this track are other tracks, its own pieces are not
local function siding(y) return line(function(x_) return x_ <= 0 and 0 or x_ < 50 and y * x_ / 50 or y end, -8, 150, 2) end
local places
local function presses(n, x_, y_)
  local now_, out = at(x_, y_), {}
  places = {}
  for i = 1, n do
    local g = P.press({ car(81, 20) }, {}, now_, { 1, 0, 0 }, {}, place)
    local m = middle(g.cars[1], 2)
    now_, out[i], places[i] = g.cars[1].pos, math.floor(m[2] + 0.5), m[1] - 1000
  end
  return table.concat(out, ' ')
end
tiles({ tracks = { track({ -150, 0, 10, 150, 0, 10 }), track(siding(5)), track(siding(-5)) },
  junctions = { { c = { 25, 1, 10 }, r = 20 }, { c = { 25, -1, 10 }, r = 20 } } })
local seen = presses(4, -30, 1)
T.check(seen == '0 5 -5 0' or seen == '0 -5 5 0', 'the sidings ahead too: ' .. seen)
tiles({ tracks = { track(line(flat(0), -150, -30)), track(line(flat(0), -30, 50)), track(line(flat(0), 50, 150)), track(line(flat(40), -150, 150)) } })
seen = presses(3, 0, 1)
T.check(seen == '0 40 0' and near(places[3], places[1], 0.5), 'a track in pieces is one track: ' .. seen)

-- a bend's best place is not as good as a straight track beside it
local function arc(r_, y0)
  local l = {}
  for d_ = -60, 60, 2 do l[#l + 1] = r_ * math.sin(d_ / r_) l[#l + 1] = y0 + r_ * (1 - math.cos(d_ / r_)) l[#l + 1] = 10 end
  return track(l)
end
tiles({ tracks = { arc(100, 0), track(line(flat(-6), -150, 150)) } })
got = P.press({ car(84, 20) }, {}, at(0, -8), { 1, 0, 0 }, {}, place)
T.check(near(middle(got.cars[1], 2)[2], -6), 'the straight one')
got = P.press({ car(84, 20) }, {}, got.cars[1].pos, { 1, 0, 0 }, {}, place)
T.check(near(middle(got.cars[1], 2)[2], -6), 'again: the straight one, not the bend')
tiles({ tracks = { arc(100, 0) } })
T.check(P.press({ car(85, 20) }, {}, at(0, 1), { 1, 0, 0 }, {}, place) ~= nil, 'nothing but a bend: the bend')

-- behind a train far along the track: the next press knows that track again
P.clear()
local function tile3(k_, x0, x1) P.add(k_, {}, { pos = { 1000, 0 }, tracks = { track(line(flat(0), x0, x1, 4)), track(line(flat(120), x0, x1, 4)) } }) end
tile3('w', -354, -118) tile3('m', -118, 118) tile3('e', 118, 354)
got = P.press({ car(86, 20) }, {}, at(-130, 1), { 1, 0, 0 }, {}, place)
local gone_ = middle(got.cars[1], 2)
local far = { id = 86, x = gone_[1], y = 0, z = 12, dx = 1, dy = 0, long = 10, wide = 1.5 }
got = P.press({ car(87, 20) }, {}, at(52, 3), { 1, 0, 0 }, { far }, place)
T.check(near(middle(got.cars[1], 2)[2], 0) and middle(got.cars[1], 2)[1] < 1000 - 90, 'behind it')
got = P.press({ car(87, 20) }, {}, got.cars[1].pos, { 1, 0, 0 }, { far }, place)
T.check(near(middle(got.cars[1], 2)[2], 120), 'again: the other track')

-- a vehicle across the track, however it lies on the metre
tiles({ tracks = { track(line(flat(0), -150, 150)) } })
for k_ = 0, 9 do
  for _, deg in ipairs({ 90, 60 }) do
    local a_ = math.rad(deg)
    local truck = { id = 92, x = 1000 + k_ / 10, y = 0, z = 12, dx = math.cos(a_), dy = math.sin(a_), long = 2.3, wide = 1.3 }
    got = P.press({ car(82 + k_, 20) }, {}, at(3, 1), { 1, 0, 0 }, { truck }, place)
    local m = middle(got.cars[1], 2)[1] - truck.x
    T.check(math.abs(m) - 10 >= 2.3 * math.cos(a_) + 1.3 * math.sin(a_), 'clear of its sides')
  end
end

-- in a street; a switch the mod has no rails to set for
tiles({ tracks = { track(line(flat(0), -150, 150)) }, street = { { 0, 0, 10, 20 } }, junctions = { { c = { 60, 0, 10 }, r = 17 } } })
got = P.press({ car(93, 20) }, {}, at(0, 1), { 1, 0, 0 }, {}, place)
x = middle(got.cars[1], 2)[1] - 1000
T.check(x + 10 <= -20, 'not in a street, nor squeezed in before the switch')

-- a loop in pieces with a vehicle on it: a train half as long as it is never on that
local ring = {}
for k_ = 0, 5 do
  local l = {}
  for d_ = 0, 60, 5 do local a_ = math.rad(k_ * 60 + d_) l[#l + 1] = 55 * math.cos(a_) l[#l + 1] = 55 * math.sin(a_) l[#l + 1] = 10 end
  ring[#ring + 1] = track(l)
end
tiles({ tracks = ring })
local cars, hooks = {}, {}
for k_ = 1, 12 do cars[k_] = car(100 + k_, 13) if k_ > 1 then hooks[k_ - 1] = { a = k_ - 1, b = k_, sa = 2 - 6.9, sb = 2 + 6.9 } end end
local worst = math.huge
for k_ = 0, 11 do
  local a_ = math.rad(k_ * 30 + 7)
  local parked_ = { id = 94, x = 1000 + 55 * math.cos(a_), y = 55 * math.sin(a_), z = 12, dx = -math.sin(a_), dy = math.cos(a_), long = 8, wide = 1.5 }
  got = P.press(cars, hooks, at(55 * math.cos(a_ + 1), 55 * math.sin(a_ + 1)), { 1, 0, 0 }, { parked_ }, place)
  for _, c_ in ipairs(got and got.cars or {}) do
    for s_ = -4.5, 8.5 do
      local m = middle(c_, s_)
      worst = math.min(worst, math.sqrt((m[1] - parked_.x) ^ 2 + (m[2] - parked_.y) ^ 2))
    end
  end
end
T.check(worst > 8, 'a loop: not over the parked one, ' .. worst)

-- not solid yet: wait, but for a nearer one that is
tiles({ tracks = { track(line(flat(0), -150, 150)) } }, { tracks = { track(line(flat(30), -150, 150)) } })
local slow = 1
local function half(t_) local f_ = place(t_) return f_, 'here', t_ ~= P._tiles()[slow].t end
local g_, waiting = P.press({ car(95, 20) }, {}, at(0, 5), { 1, 0, 0 }, {}, half)
T.check(g_ == nil and waiting, 'the nearest is still loading')
slow = 2
T.check(P.press({ car(95, 20) }, {}, at(0, 5), { 1, 0, 0 }, {}, half) ~= nil, 'one farther off does not matter')

-- old tiles, tiles without tracks
P.clear()
P.add('old', {}, { pieces = {}, junctions = {}, x = {} })
P.add('none', {}, nil)
T.check(not P.any() and P.press({ car(60, 10) }, {}, at(0, 1), { 1, 0, 0 }, {}, place) == nil, 'nothing sent: nothing')
R.clear()
R.add('only', {}, { pieces = {}, junctions = {}, x = {}, tracks = { track(line(flat(0), 0, 10)) } })
T.check(R.count() == 0, 'a tile with plain track costs nothing each frame')

-- ---------------------------------------------------------------------------- roads.putOnRails: the game's vehicles
local roads = require('beamngEarth/roads')
local function vehicle(id, x_, y_, yaw, jbeam)
  local v = { id = id, x = x_, y = y_, z = 11, yaw = yaw, moved = nil, stopped = false }
  local function fwd() return math.cos(v.yaw), math.sin(v.yaw) end
  -- nodes 1..8: the wheels' axles, 10 / 11: the couplers before and behind
  local nodes = {}
  local function node(n, s_, l_) nodes[n] = { s_, l_ } end
  for i, s_ in ipairs({ 4, -4 }) do
    node(4 * i - 3, s_, -0.7) node(4 * i - 2, s_, -0.8) node(4 * i - 1, s_, 0.7) node(4 * i, s_, 0.8)
  end
  node(10, 6.2, 0) node(11, -6.2, 0)
  function v:getID() return self.id end
  function v:getActive() return true end
  function v:getJBeamFilename() return jbeam or 'loco' end
  function v:getPosition() return vec3(self.x, self.y, self.z) end
  function v:getDirectionVector() local a_, b_ = fwd() return vec3(a_, b_, 0) end
  function v:getDirectionVectorUp() return vec3(0, 0, 1) end
  function v:getVelocity() return vec3(0, 0, 0) end
  function v:getSpawnWorldOOBB()
    return { getHalfExtents = function() return vec3(1.5, 6, 2) end, getCenter = function() return vec3(self.x, self.y, self.z + 1) end,
      getMatrix = function() return { toQuatF = function() return quat(0, 0, 0, 1) end } end }
  end
  function v:getWheelCount() return 4 end
  function v:getWheelAxisNodes(i) return { 2 * i + 1, 2 * i + 2 } end
  function v:getNodePosition(n)
    local a_, b_ = fwd()
    return vec3(a_ * nodes[n][1] + b_ * nodes[n][2], b_ * nodes[n][1] - a_ * nodes[n][2], 0)
  end
  function v:setClusterPosRelRot(n, px, py, pz, qx, qy, qz, qw)
    T.check(n == -1, 'the whole vehicle')
    local a_, b_ = fwd()
    local nx, ny = geodesy.beamngRotate(qx, qy, qz, qw, a_, b_, 0)
    self.x, self.y, self.z, self.yaw, self.moved = px, py, pz, math.atan2(ny, nx), true
  end
  function v:applyClusterVelocityScaleAdd(_, scale) self.stopped = scale == 0 end
  function v:setOriginalTransform(px, py) self.home = { px, py } end
  return v
end
local loco2, wagon, parked = vehicle(1, 10, 6, 1.2), vehicle(2, 30, 9, -2), vehicle(3, 0, 40, 0)
local list = { loco2, wagon, parked }
be.getObjectCount = function() return #list end
be.getObject = function(_, i) return list[i + 1] end
be.getPlayerVehicle = function() return list[1] end
scenetree.findObjectById = function(id) for _, v in ipairs(list) do if v.id == id then return v end end end
P.clear()
local tile = { railcol = 1, colWant = {} }
P.add('k', tile, { pos = { 100, 0 }, tracks = { track(line(flat(0), -250, 50)) } })
local couplings = { { veh = 1, trailer = 2, node = 11, trailerNode = 10 }, { veh = 7, trailer = 8, node = 1, trailerNode = 1 } }
local what, gauge, kept = roads.putOnRails(couplings, geodesy)
T.check(what == 'placed' and near(gauge, 1.435) and #kept == 1 and kept[1] == couplings[1], 'placed, its coupling to attach again')
T.check(near(loco2.y, 0) and near(wagon.y, 0) and near(math.abs(math.cos(loco2.yaw)), 1, 1e-6), 'both on the track')
local fx = math.cos(loco2.yaw)
T.check(near(loco2.x - 6.2 * fx, wagon.x + 6.2 * math.cos(wagon.yaw)), 'coupler to coupler')
T.check(near(loco2.z - 1, 10 + P.DROP_M) and loco2.stopped and wagon.stopped and not parked.moved, 'on the rails, standing; the parked one left')
T.check(near(loco2.home[1], loco2.x) and near(loco2.home[2], 0), 'a reset puts it back there')
_G.MPVehicleGE = { isOwn = function(id) return id ~= 2 end }
wagon.moved, wagon.y = nil, 60
T.check(roads.putOnRails(couplings, geodesy) == 'placed' and not wagon.moved, 'BeamMP: another player\'s car is left alone')
MPVehicleGE.isOwn = function() return false end
T.check(roads.putOnRails(couplings, geodesy) == 'walking', '... and so is one watched')
_G.MPVehicleGE = nil
list[1] = vehicle(1, 10, 6, 0, 'unicycle')
T.check(roads.putOnRails({}, geodesy) == 'walking' and not list[1].moved, 'on foot: nothing')
list[1] = loco2
-- a wagon whose coupling broke, left far behind; one that only came off
wagon.x, wagon.y, wagon.moved = 900, 700, nil
T.check(roads.putOnRails(couplings, geodesy) == 'placed' and not wagon.moved, 'a wagon lost on the way stays there')
wagon.x, wagon.y, wagon.yaw = loco2.x - 18 * math.cos(loco2.yaw), 5, 1
T.check(roads.putOnRails(couplings, geodesy) == 'placed' and wagon.moved and near(wagon.y, 0), 'one that came off here comes along')
-- a wagon in the middle: its rear coupling is looked at by itself
local tail = vehicle(4, wagon.x - 13, 0, 0)
list[4] = tail
wagon.yaw, loco2.yaw = 0, 0
local three = { { veh = 1, trailer = 2, node = 11, trailerNode = 10 }, { veh = 2, trailer = 4, node = 11, trailerNode = 10 } }
local _, _, all = roads.putOnRails(three, geodesy)
T.check(#all == 2 and not all[1].both and all[2].both and tail.moved, 'three in a row, the middle one at both ends')
-- the engine ran round: coupled at the other end, its broken coupling still in the list
loco2.x, wagon.x, tail.x = 0, 24.8, 12.4
loco2.y, wagon.y, tail.y, loco2.yaw, wagon.yaw, tail.yaw = 0, 0, 0, 0, 0, 0
local round = { { veh = 1, trailer = 2, node = 11, trailerNode = 10 }, { veh = 2, trailer = 4, node = 11, trailerNode = 10 },
  { veh = 4, trailer = 1, node = 11, trailerNode = 10 } }
for _, c in ipairs(round) do c.both = true end
_, _, all = roads.putOnRails(round, geodesy)
T.check(#all == 2 and all[1] ~= round[1] and all[2] ~= round[1], 'the broken coupling does not count')
T.check(not round[2].both and round[3].both, 'only the middle car is still coupled at both ends')
list[4] = nil
-- rails that carry nothing yet
loco2.moved, tile.colWant.railcol, tile.railcol = nil, true, nil
T.check(roads.putOnRails({}, geodesy) == 'loading' and not loco2.moved, 'a track not made yet: wait')
tile.railcol, tile.colAt = 1, { railcol = 1e9 }
T.check(roads.putOnRails({}, geodesy) == 'loading' and not loco2.moved, '... nor seen by a collision rebuild')
P.clear()
T.check(roads.putOnRails({}, geodesy) == 'none', 'no track')

-- the lines of a big station: a press is a moment
math.randomseed(1)
local many = {}
for i = 1, 60 do
  many[i] = track(line(function(x_) return i * 4.5 + 2 * math.sin(x_ / 40) end, -118, 118, 4))
end
local sets = {}
for i = 1, 9 do sets[i] = { tracks = many, pos = nil } end
P.clear()
for i = 1, 9 do P.add(i, { dx = ((i - 1) % 3 - 1) * 236, dy = (math.floor((i - 1) / 3) - 1) * 300 }, sets[i]) end
local t0 = os.clock()
P.press({ car(70, 200) }, {}, { 0, 100, 11 }, { 1, 0, 0 }, {}, function(t) return function(x_, y_, z_) return x_ + t.dx, y_ + t.dy, z_ end, t end)
print(string.format('station press: %.0f ms', (os.clock() - t0) * 1000))
T.done('railplace')
