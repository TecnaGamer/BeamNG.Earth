-- luajit mod/tests/test_edgeguard.lua  (never fall out of the world, edgeguard.lua; docs/ROADMAP.md "Robustness" 2)
-- Driven like the game with stubs: a vehicle whose velocity the guard sets (applyClusterVelocityScaleAdd
-- with scale 0) and a ground ray (castRayStatic) over a flat block. Checks: a car driving at an edge is
-- warned, then braked at no more than DECEL and comes to rest STOP_M inside, never past the edge, at
-- 30 and 134 m/s and diagonally into a corner; along the edge and back inwards it drives freely; far
-- inside nothing is called (no ray); a jump or an aircraft over the block is never touched and an
-- aircraft flies off the block untouched; a car that went off the edge and dropped is set down inside
-- once (safeTeleport without a reset, velocity zeroed), rate-limited; the ground ray's miss.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local edgeguard = require('beamngEarth/edgeguard')
local lattice = require('beamngEarth/lattice')

lattice.configure(512, 2.0)
require('beamngEarth/follow').configure()
local BOX = { lattice.groundBox(0, 0) } -- [-512, 510]
T.check(BOX[1] == -512 and BOX[3] == 510, '512 block: collidable [c-512, c+510]')
local GROUND_Z = 100

local rays = 0
function castRayStatic(from, dir_, len)
  rays = rays + 1
  local inside = from.x >= BOX[1] and from.x <= BOX[3] and from.y >= BOX[2] and from.y <= BOX[4]
  if not inside then return len + 1 end -- off the block: nothing below (a miss returns >= the length)
  local d = from.z - GROUND_Z
  if d < 0 or d > len then return len + 1 end
  return d
end
function quatFromDir(d) return { d = d } end
local teleports = {}
spawn = { safeTeleport = function(v, pos, rot, a, b, c, d, reset)
  teleports[#teleports + 1] = { pos = vec3(pos), reset = reset, rot = rot }
  v.pos = vec3(pos.x, pos.y, GROUND_Z + 0.5)
end }

-- the game's pause (simTimeAuthority): physics stands still while paused
simTimeAuthority = { paused = false }
function simTimeAuthority.pause(on) simTimeAuthority.paused = on and true or false end
function simTimeAuthority.getPause() return simTimeAuthority.paused end

local function newVeh(x, y, z, vx, vy)
  local v = { pos = vec3(x, y, z), vel = vec3(vx, vy, 0), sets = 0 }
  function v:getPosition() return vec3(self.pos) end
  function v:getVelocity() return vec3(self.vel) end
  function v:getDirectionVector() return vec3(1, 0, 0) end
  function v:applyClusterVelocityScaleAdd(node, scale, ax, ay, az)
    self.sets = self.sets + 1
    self.lastNode, self.lastScale = node, scale
    self.vel = vec3(self.vel.x * scale + ax, self.vel.y * scale + ay, self.vel.z * scale + az)
  end
  return v
end

-- a drive: the car keeps its velocity (the driver holds the throttle), physics integrates
local function drive(veh, frames, dt, onFrame)
  local g = edgeguard.new()
  local clock, out = 0, { modes = {}, maxDecel = 0, minEdge = math.huge, firstWarn = nil, firstHold = nil }
  for f = 1, frames do
    clock = clock + dt
    local before = vec3(veh.vel)
    local mode = edgeguard.update(g, veh, BOX, clock)
    out.modes[mode] = (out.modes[mode] or 0) + 1
    if mode == 'warn' and not out.firstWarn then out.firstWarn = { f = f, x = veh.pos.x, y = veh.pos.y } end
    if mode == 'hold' and not out.firstHold then out.firstHold = { f = f, x = veh.pos.x } end
    -- (the last 1 m/s to rest brakes up to ~8 m/s^2: the profile is sampled once a frame; not counted)
    local dv = (before - veh.vel):length() / dt
    if dv > out.maxDecel and f > 1 and before:length() > 1 then out.maxDecel = dv end
    if not simTimeAuthority.paused then veh.pos = veh.pos + vec3(veh.vel.x * dt, veh.vel.y * dt, veh.vel.z * dt) end
    local p = veh.pos
    out.minEdge = math.min(out.minEdge, p.x - BOX[1], BOX[3] - p.x, p.y - BOX[2], BOX[4] - p.y)
    if onFrame then onFrame(f, g, mode) end
  end
  out.g = g
  return out
end

------------------------------------------------------------------------------------------
-- the pause at the edge (the user, 2026-10-18: the game's own pause instead of the soft wall)

T.check(edgeguard.warnDistance(0) == edgeguard.WARN_M and edgeguard.warnDistance(60) > 300, 'warn distance grows with speed')
-- a healthy server's cap (follow.warnCap): no farther than an on-time block leaves the car (150 mph down Midtown warned
-- on every block, 2026-11-02); below the cap, and at low speed, as before
T.check(edgeguard.warnDistance(67, 289) == 289 and edgeguard.warnDistance(67) > 400, '150 mph: capped when healthy')
T.check(edgeguard.warnDistance(20, 289) == edgeguard.warnDistance(20), 'slow: the cap changes nothing')
T.check(edgeguard.warnDistance(0, 50) == edgeguard.WARN_M, 'never below WARN_M')
do
  local g = edgeguard.new()
  local inp = { clock = 0, x = BOX[3] - 350, y = 0, z = GROUND_Z, vx = 67, vy = 0, box = BOX, ground = 0.5 }
  T.check(edgeguard.step(g, inp) == 'warn', '150 mph, 350 m from the edge, no cap: warned')
  inp.warnCap = 289
  T.check(edgeguard.step(g, inp) == 'clear', '... with the healthy cap: clear (the next block is on time there)')
  inp.x = BOX[3] - 250
  T.check(edgeguard.step(g, inp) == 'warn', '... 250 m from the edge: warned (the block is late)')
end

local veh = newVeh(0, 0, GROUND_Z + 0.5, 30, 0)
local r = drive(veh, 60 * 40, 1 / 60)
T.check(r.firstWarn and r.firstWarn.x < BOX[3] - edgeguard.WARN_M + 1, '30 m/s east: warned >= 150 m before the edge')
T.check(r.firstHold and r.firstHold.x > r.firstWarn.x and simTimeAuthority.paused, '... then the game paused')
T.check(r.minEdge >= edgeguard.STOP_M - 0.5, string.format('never past the stop line (%.2f m inside)', r.minEdge))
T.check(veh.sets == 0 and veh.vel.x == 30, 'the car is never touched (its speed kept for the resume)')
T.check(r.g.pausedByUs, 'the guard knows it paused')
-- the player resumes to drive back inwards: no new pause meanwhile
simTimeAuthority.pause(false)
veh.vel = vec3(-15, 0, 0)
local g0 = r.g
local clock0 = 40
for f = 1, 60 do
  edgeguard.update(g0, veh, BOX, clock0 + f / 60)
  if not simTimeAuthority.paused then veh.pos = veh.pos + vec3(veh.vel.x / 60, 0, 0) end
end
T.check(not simTimeAuthority.paused and not g0.pausedByUs, 'resumed by the player: driving inwards, no pause')
-- a car at rest reading a velocity it does not have (a BeamMP spawn read 2346 mph): never held, frame after frame
do
  simTimeAuthority.pause(false)
  local g = edgeguard.new()
  local v3 = newVeh(0, -9, GROUND_Z + 0.5, 1048, 0)
  local holds = 0
  for f = 1, 120 do
    edgeguard.update(g, v3, BOX, 50 + f / 60)
    if simTimeAuthority.paused then holds = holds + 1 end
  end
  T.check(holds == 0 and not g.pausedByUs, 'a phantom speed at rest: never held')
  local vx = edgeguard.plausible({ lastX = 0, lastY = 0, lastT = 0 }, 1 / 60, 100 / 60, 0, 100, 0)
  T.check(math.abs(vx - 100) < 1e-6, 'plausible: a real 100 m/s kept')
  vx = edgeguard.plausible({}, 1, 0, 0, 1048, 0)
  T.check(math.abs(vx - edgeguard.SPEED_SLACK) < 1e-6, 'plausible: no sample: SPEED_SLACK at most')
end
-- a teleport: the car jumps far in one frame and reads a phantom speed towards an edge (8225 mph): no hold that the
-- next frame would end (it started again every frame); near the edge it is still paused
do
  simTimeAuthority.pause(false)
  local g = edgeguard.new()
  local v4 = newVeh(-2000, 0, GROUND_Z + 0.5, 3677, 0)
  edgeguard.update(g, v4, BOX, 60)
  v4.pos = vec3(0, 0, GROUND_Z + 0.5)
  local flips, was = 0, false
  for f = 1, 60 do
    edgeguard.update(g, v4, BOX, 60 + f / 60)
    if simTimeAuthority.paused ~= was then flips, was = flips + 1, simTimeAuthority.paused end
  end
  T.check(flips == 0, 'a teleport with a phantom speed: no hold flapping (' .. flips .. ' flips)')
  local st = edgeguard.new()
  local mode = edgeguard.step(st, { clock = 1, x = 0, y = 0, z = GROUND_Z + 0.5, vx = 3677, vy = 0, box = BOX, ground = 0.5 })
  T.check(mode ~= 'hold', 'step: 3677 m/s at the centre: no hold yet')
  mode = edgeguard.step(st, { clock = 1, x = BOX[3] - edgeguard.STOP_M - 40, y = 0, z = GROUND_Z + 0.5, vx = 3677, vy = 0,
    box = BOX, ground = 0.5 })
  T.check(mode == 'hold', 'step: the same speed 40 m before the stop line: held')
end
-- the block follows while paused: the car well inside the new box resumes by itself
do
  local g = edgeguard.new()
  local v2 = newVeh(BOX[3] - edgeguard.STOP_M - 5, 0, GROUND_Z + 0.5, 30, 0)
  g.lastX, g.lastY, g.lastT = v2.pos.x - 0.5, 0, 1 - 1 / 60      -- (the frame before: it drove here at 30 m/s)
  edgeguard.update(g, v2, BOX, 1)
  T.check(simTimeAuthority.paused and g.pausedByUs, 'heading off the edge: paused')
  local moved = { BOX[1] + 512, BOX[2], BOX[3] + 512, BOX[4] }
  edgeguard.update(g, v2, BOX, 2)
  T.check(simTimeAuthority.paused, 'the block not followed yet: still paused')
  edgeguard.update(g, v2, moved, 3)
  T.check(not simTimeAuthority.paused and not g.pausedByUs, 'the block followed: resumed by itself')
  -- the player had paused the game already: the guard never resumes it
  local g2 = edgeguard.new()
  simTimeAuthority.pause(true)
  edgeguard.update(g2, newVeh(BOX[3] - edgeguard.STOP_M - 5, 0, GROUND_Z + 0.5, 30, 0), BOX, 4)
  T.check(not g2.pausedByUs, 'already paused by the player: not the guard\'s pause')
  simTimeAuthority.pause(false)
end

-- 134 m/s: paused before the stop line, never off the block
veh = newVeh(-400, 0, GROUND_Z + 0.5, 134, 0)
r = drive(veh, 60 * 20, 1 / 60)
T.check(r.minEdge >= edgeguard.STOP_M - 1, string.format('134 m/s: stays on the block (%.2f m inside)', r.minEdge))
T.check(simTimeAuthority.paused, '134 m/s: paused')
simTimeAuthority.pause(false)
-- diagonally into the NE corner
veh = newVeh(100, 100, GROUND_Z + 0.5, 25, 25)
r = drive(veh, 60 * 30, 1 / 60)
T.check(r.minEdge >= edgeguard.STOP_M - 0.5, 'corner: paused before either edge')
simTimeAuthority.pause(false)

------------------------------------------------------------------------------------------
-- far inside: nothing called

rays = 0
veh = newVeh(0, 0, GROUND_Z + 0.5, 5, 0)
sets = veh.sets
local g = edgeguard.new()
T.check(edgeguard.update(g, veh, BOX, 1) == 'clear' and rays == 0 and veh.sets == sets, 'far inside: clear, no ray, no call')

------------------------------------------------------------------------------------------
-- off the ground: never touched

veh = newVeh(BOX[3] - 30, 0, GROUND_Z + 12, 30, 0) -- a jump 12 m above the ground near the edge
g = edgeguard.new()
T.check(edgeguard.update(g, veh, BOX, 1) == 'air' and veh.sets == 0, 'airborne over the block: untouched')
-- an aircraft at 500 m flies off the block: never stopped, never rescued
veh = newVeh(0, 0, GROUND_Z + 500, 80, 0)
teleports = {}
r = drive(veh, 60 * 20, 1 / 60)
T.check(veh.sets == 0 and #teleports == 0 and veh.pos.x > BOX[3] + 500, 'an aircraft flies off the block untouched')
-- a low aircraft that took off near the edge and climbs off the block: above its ground, never rescued
veh = newVeh(BOX[3] - 200, 0, GROUND_Z + 0.5, 70, 0)
teleports = {}
r = drive(veh, 60 * 10, 1 / 60, function(f, gg, mode)
  if f == 5 then veh.vel = vec3(70, 0, 8) end -- lift off at once
end)
T.check(#teleports == 0, 'a climbing aircraft leaving the block: no rescue')

------------------------------------------------------------------------------------------
-- rescue: the car went off the edge (the server died with the car already there) and falls

teleports = {}
g = edgeguard.new()
veh = newVeh(BOX[3] - 3, 50, GROUND_Z + 0.5, 0, 0)
edgeguard.update(g, veh, BOX, 1) -- on the ground near the edge: its ground recorded
T.check(g.lastGroundZ and math.abs(g.lastGroundZ - GROUND_Z) < 1e-9, 'the ground under the car is recorded near the edge')
veh.pos = vec3(BOX[3] + 4, 50, GROUND_Z - 1)
veh.vel = vec3(10, 0, -5)
T.check(edgeguard.update(g, veh, BOX, 1.1) == 'air' and #teleports == 0, 'off the edge, not yet below its ground: nothing yet')
veh.pos = vec3(BOX[3] + 6, 50, GROUND_Z - 4)
T.check(edgeguard.update(g, veh, BOX, 1.2) == 'hold' and #teleports == 1, 'dropped below its ground: rescued')
local tp = teleports[1]
T.near(tp.pos.x, BOX[3] - edgeguard.STOP_M, 1e-9, 'set down STOP_M inside the edge')
T.near(tp.pos.y, 50, 1e-9, '... at the same place along it')
T.check(tp.pos.z == GROUND_Z + 1 and tp.reset == false, '... above its last ground, without a reset (damage kept)')
T.check(veh.vel:length() == 0, '... and stopped')
veh.pos = vec3(BOX[3] + 8, 50, GROUND_Z - 8)
edgeguard.update(g, veh, BOX, 1.5)
T.check(#teleports == 1, 'rescues are rate-limited (one per RESCUE_GAP_S)')
edgeguard.update(g, veh, BOX, 2.3)
T.check(#teleports == 2, '... and repeated after it')
veh.pos = vec3(BOX[3] + 8, 50, GROUND_Z - 8)
edgeguard.update(g, veh, BOX, 1.2 + edgeguard.RESCUE_WINDOW_S + 5)
T.check(#teleports == 2, 'long after it left the ground: not rescued (not ours to catch)')
-- a new world frame (core: an anchor committed): the remembered ground height is the old frame's
g = edgeguard.new()
veh = newVeh(BOX[3] - 3, 50, GROUND_Z + 0.5, 0, 0)
edgeguard.update(g, veh, BOX, 30)
edgeguard.newFrame(g)
veh.pos = vec3(BOX[3] + 6, 50, GROUND_Z - 40) -- e.g. the new anchor's origin 40 m higher, off the block
T.check(edgeguard.update(g, veh, BOX, 30.5) == 'air' and #teleports == 2,
  'after a frame change: no rescue from the old frame\'s ground height')

------------------------------------------------------------------------------------------
-- the grace after a resume by hand: by distance driven, not 5 s (tq187: 5 s = ~60 m at 44 km/h, then paused again)
do
  local GRACE_M = edgeguard.RESUME_GRACE_M or 128
  -- 16 m from the north edge, driving along it and slowly outwards: held, then resumed by the player. tick(): one
  -- frame at 60 Hz, the car moving while the game runs (a real sample each frame: plausible() keeps its speed)
  local clock = 100
  local function tick(g, v, box)
    clock = clock + 1 / 60
    if not simTimeAuthority.paused then v.pos = v.pos + vec3(v.vel.x / 60, v.vel.y / 60, 0) end
    edgeguard.update(g, v, box, clock)
  end
  local function resumed(box)
    simTimeAuthority.pause(false)
    local g = edgeguard.new()
    local v = newVeh(-12.5 / 60, box[4] - 16 - 0.5 / 60, GROUND_Z + 0.5, 12.5, 0.5)
    edgeguard.update(g, v, box, clock)
    tick(g, v, box)
    T.check(simTimeAuthority.paused and g.pausedByUs, 'grace: along the edge, slowly outwards: held')
    simTimeAuthority.pause(false)
    return g, v
  end
  local g, v = resumed(BOX)
  local x0, again = v.pos.x, nil
  for _ = 1, 60 * 20 do
    tick(g, v, BOX)
    if simTimeAuthority.paused then again = v.pos.x - x0; break end
  end
  T.check(again ~= nil and again >= GRACE_M - 1 and again <= GRACE_M + 5,
    string.format('resumed: no new pause for %d m driven (paused again after %s m)', GRACE_M, tostring(again)))
  -- the block changed (the box moved): the grace ends at once
  g, v = resumed(BOX)
  tick(g, v, BOX)
  T.check(not simTimeAuthority.paused, 'grace: just resumed, the same block: driving on')
  local moved = { BOX[1] + 128, BOX[2], BOX[3] + 128, BOX[4] }
  tick(g, v, moved)
  T.check(simTimeAuthority.paused and g.grace == nil, 'grace: the block changed: held again at once')
  -- a new frame (an anchor committed) ends it too
  g, v = resumed(BOX)
  tick(g, v, BOX)
  edgeguard.newFrame(g)
  edgeguard.update(g, v, BOX, clock)   -- (a fresh sample after the new frame)
  tick(g, v, BOX)
  T.check(simTimeAuthority.paused, 'grace: a new frame: held again')
  -- a rescue ends it: the car off the edge, dropped, set down inside: the guard protects it again
  g, v = resumed(BOX)
  tick(g, v, BOX)
  v.pos = vec3(v.pos.x, BOX[4] + 5, GROUND_Z - 10)
  local nt = #teleports
  edgeguard.update(g, v, BOX, clock + 0.1)
  T.check(#teleports == nt + 1 and g.grace == nil, 'grace: a rescue ends it')
  T.check(edgeguard.new().grace == nil, 'grace: none on a new guard (its work runs only while one is on)')
  -- the grace ends the first frame it has run out or the block changed, with no pause check needed (far inside, driving
  -- inwards): no distance work after it (Codex stallfix #11)
  do
    simTimeAuthority.pause(false)
    local gi = edgeguard.new()
    local vi = newVeh(0, 0, GROUND_Z + 0.5, 30, 0)
    edgeguard.startGrace(gi, nil, nil, nil)
    for _ = 1, 60 * 5 do tick(gi, vi, BOX) end     -- 150 m driven far inside: 'clear' every frame
    T.check(gi.grace == nil and not simTimeAuthority.paused, 'grace: driven RESUME_GRACE_M far inside: ended')
    edgeguard.startGrace(gi, nil, nil, nil)
    tick(gi, vi, BOX)
    T.check(gi.grace ~= nil, 'grace: just started: runs')
    tick(gi, vi, { BOX[1] + 128, BOX[2], BOX[3] + 128, BOX[4] })
    T.check(gi.grace == nil, 'grace: the block changed far inside: ended')
  end
  -- resumed pointing outwards: the grace lets it drive on inside the loaded ground, never past the edge (Codex stallfix
  -- #6: it crossed the edge ~20 m later with most of the 128 m grace left)
  do
    simTimeAuthority.pause(false)
    local go = edgeguard.new()
    local vo = newVeh(0, BOX[4] - 30 - 12.5 / 60, GROUND_Z + 0.5, 0, 12.5)
    edgeguard.update(go, vo, BOX, clock)
    local held = false
    for _ = 1, 60 * 3 do
      tick(go, vo, BOX)
      if simTimeAuthority.paused then held = true; break end
    end
    T.check(held and go.pausedByUs and go.grace == nil, 'outwards: held at the stop line')
    simTimeAuthority.pause(false)     -- the player resumes, still pointing outwards at 12.5 m/s
    local maxY = vo.pos.y
    for _ = 1, 60 * 3 do
      tick(go, vo, BOX)
      maxY = math.max(maxY, vo.pos.y)
      if simTimeAuthority.paused then break end
    end
    T.check(go.grace ~= nil, 'outwards: resumed by hand, a grace runs')
    T.check(simTimeAuthority.paused and maxY <= BOX[4] - edgeguard.EDGE_STOP_M + 0.5,
      string.format('outwards in a grace: paused before the edge (%.1f m inside)', BOX[4] - maxY))
    simTimeAuthority.pause(false)     -- resumed again: still never past it
    for _ = 1, 60 * 3 do
      tick(go, vo, BOX)
      maxY = math.max(maxY, vo.pos.y)
      if simTimeAuthority.paused then break end
    end
    T.check(simTimeAuthority.paused and maxY < BOX[4], string.format('outwards, resumed again: held inside (%.1f m)', BOX[4] - maxY))
  end
end
simTimeAuthority.pause(false)

------------------------------------------------------------------------------------------
-- Codex stallfix #6: a creep outwards (at most PAUSE_MIN_SPEED) never crosses the edge, in a grace or not; a resume by
-- hand is not paused again at once on the same velocity, and braking or turning inwards after it is never paused
do
  local clock = 500
  -- one 60 Hz frame; decel: m/s^2 the car brakes at (its speed towards +y cut, never below 0)
  local function tick(g, v, decel)
    clock = clock + 1 / 60
    if not simTimeAuthority.paused then
      if decel then v.vel = vec3(v.vel.x, math.max(0, v.vel.y - decel / 60), 0) end
      v.pos = v.pos + vec3(v.vel.x / 60, v.vel.y / 60, 0)
    end
    edgeguard.update(g, v, BOX, clock)
  end
  local function creepTo(g, v)
    local maxY = v.pos.y
    for _ = 1, 60 * 120 do
      tick(g, v)
      maxY = math.max(maxY, v.pos.y)
      if simTimeAuthority.paused or v.pos.y > BOX[4] then break end
    end
    return maxY
  end
  -- creeping outwards at 0.2 m/s, 8 m from the north edge: no grace
  simTimeAuthority.pause(false)
  local gc = edgeguard.new()
  local vc = newVeh(0, BOX[4] - 8, GROUND_Z + 0.5, 0, 0.2)
  edgeguard.update(gc, vc, BOX, clock)
  local maxY = creepTo(gc, vc)
  T.check(simTimeAuthority.paused and gc.pausedByUs and maxY <= BOX[4] - edgeguard.EDGE_STOP_M + 0.05,
    string.format('a creep outwards: paused EDGE_STOP_M inside the edge (%.2f m inside)', BOX[4] - maxY))
  -- ... and in a grace (resumed by hand at 8 m: past the reaction time, the creep is held at the edge margin)
  simTimeAuthority.pause(false)
  gc = edgeguard.new()
  vc = newVeh(0, BOX[4] - 8, GROUND_Z + 0.5, 0, 0.2)
  edgeguard.update(gc, vc, BOX, clock)
  edgeguard.startGrace(gc, vc.pos.x, vc.pos.y, BOX)
  maxY = creepTo(gc, vc)
  T.check(simTimeAuthority.paused and maxY <= BOX[4] - edgeguard.EDGE_STOP_M + 0.05,
    string.format('a creep outwards in a grace: paused EDGE_STOP_M inside the edge (%.2f m inside)', BOX[4] - maxY))
  -- 12 m/s outwards from 60 m: held at the stop line, resumed by hand, held again by the edge rule (in the grace); the
  -- player resumes with the same velocity
  local function heldAt20()
    simTimeAuthority.pause(false)
    local g = edgeguard.new()
    local v = newVeh(0, BOX[4] - 60, GROUND_Z + 0.5, 0, 12)
    edgeguard.update(g, v, BOX, clock)
    for n = 1, 2 do
      for _ = 1, 60 * 5 do
        tick(g, v)
        if simTimeAuthority.paused then break end
      end
      T.check(simTimeAuthority.paused and g.pausedByUs, 'outwards at 12 m/s: held ' .. n)
      simTimeAuthority.pause(false)
    end
    T.check(g.grace ~= nil and BOX[4] - v.pos.y < edgeguard.STOP_M, string.format(
      '... the second time by the edge rule in a grace (%.1f m inside)', BOX[4] - v.pos.y))
    return g, v
  end
  local g, v = heldAt20()
  tick(g, v)
  tick(g, v)
  T.check(not simTimeAuthority.paused, 'resumed by hand on the same outward velocity: not paused again at once')
  -- ... braking hard after the resume, enough to stop EDGE_STOP_M inside the edge: never paused again (it is the
  -- recovery; the rescue catches a car that still leaves the block)
  local again = false
  for _ = 1, 60 * 5 do
    tick(g, v, 12)
    if simTimeAuthority.paused then again = true; break end
    if v.vel.y <= 0 then break end
  end
  T.check(not again and BOX[4] - v.pos.y >= edgeguard.EDGE_STOP_M - 0.1,
    string.format('braking after the resume: not paused again (stopped %.1f m inside)', BOX[4] - v.pos.y))
  -- ... braking too gently to stop EDGE_STOP_M inside (8 m/s^2 from 12 m/s ~11.6 m from the edge): paused again inside
  g, v = heldAt20()
  tick(g, v)
  tick(g, v)
  again = false
  for _ = 1, 60 * 5 do
    tick(g, v, 8)
    if simTimeAuthority.paused then again = true; break end
    if v.vel.y <= 0 then break end
  end
  T.check(again and v.pos.y < BOX[4], string.format('braking too little after the resume: paused again inside (%.1f m)',
    BOX[4] - v.pos.y))
  -- ... turning inwards after the resume: never paused again
  g, v = heldAt20()
  tick(g, v)
  v.vel = vec3(0, -5, 0)
  again = false
  for _ = 1, 60 * 2 do
    tick(g, v)
    if simTimeAuthority.paused then again = true; break end
  end
  T.check(not again and not g.pausedByUs, 'turning inwards after the resume: not paused again')
  -- ... coasting on outwards after the resume (no braking): paused again once the reaction time is up, inside the edge
  g, v = heldAt20()
  maxY, again = v.pos.y, false
  for _ = 1, 60 * 2 do
    tick(g, v)
    maxY = math.max(maxY, v.pos.y)
    if simTimeAuthority.paused then again = true; break end
  end
  T.check(again and maxY < BOX[4], string.format('no braking after the resume: paused again inside (%.1f m)', BOX[4] - maxY))
  -- tq187 review #4: resumed by hand at 40 m/s 26 m from the edge, the driver lifts off: the drag and the engine slow the
  -- car by 2 m/s^2 (more than BRAKE_DECEL), far too little to stop: paused again before the edge (it drove off the
  -- block: the braking exemption had no stopping check)
  local function resumedAt(dist, speed)
    simTimeAuthority.pause(true)
    local gr = edgeguard.new()
    local vr = newVeh(0, BOX[4] - dist, GROUND_Z + 0.5, 0, speed)
    gr.pausedByUs = true
    edgeguard.update(gr, vr, BOX, clock)          -- (held: its position sample taken)
    simTimeAuthority.pause(false)                 -- the player resumes
    return gr, vr
  end
  g, v = resumedAt(26, 40)
  maxY, again = v.pos.y, false
  for _ = 1, 60 * 3 do
    tick(g, v, 2)
    maxY = math.max(maxY, v.pos.y)
    if simTimeAuthority.paused then again = true; break end
  end
  T.check(again and maxY < BOX[4], string.format('lifting off at 40 m/s after the resume: paused before the edge (%.1f m)',
    BOX[4] - maxY))
  -- ... a car that really brakes (8 m/s^2 from 8 m/s, 10 m from the edge: at rest 6 m inside): never paused again
  g, v = resumedAt(10, 8)
  again = false
  for _ = 1, 60 * 3 do
    tick(g, v, 8)
    if simTimeAuthority.paused then again = true; break end
    if v.vel.y <= 0 then break end
  end
  T.check(not again and v.vel.y <= 0 and BOX[4] - v.pos.y >= edgeguard.EDGE_STOP_M,
    string.format('braking in time after the resume: not paused again (at rest %.1f m inside)', BOX[4] - v.pos.y))
  -- ... the same braking read with a jittery velocity (+-0.05 m/s frame to frame: one frame's difference reads 2 to 14
  -- m/s^2): the deceleration over 3 steps still sees braking in time
  g, v = resumedAt(10, 8)
  local k = 0
  function v:getVelocity() k = k + 1; return vec3(self.vel.x, self.vel.y + ((k % 2 == 0) and 0.05 or -0.05), 0) end
  again = false
  for _ = 1, 60 * 3 do
    tick(g, v, 8)
    if simTimeAuthority.paused then again = true; break end
    if v.vel.y <= 0 then break end
  end
  T.check(not again, string.format('braking in time, noisy velocity: not paused again (%.1f m inside)', BOX[4] - v.pos.y))
end
simTimeAuthority.pause(false)

------------------------------------------------------------------------------------------
-- the ground ray

castRayStatic = nil
T.check(edgeguard.groundBelow(vec3(0, 0, GROUND_Z + 1)) == nil, 'no ray function: no ground (nothing acts)')
function castRayStatic(from, d, len) return len end
T.check(edgeguard.groundBelow(vec3(0, 0, 0)) == nil, 'a miss (the full length): no ground')
function castRayStatic(from, d, len) return edgeguard.RAY_UP + 0.4 end
T.near(edgeguard.groundBelow(vec3(0, 0, 0)), 0.4, 1e-12, 'a hit: the height above the ground')

T.done('test_edgeguard')
