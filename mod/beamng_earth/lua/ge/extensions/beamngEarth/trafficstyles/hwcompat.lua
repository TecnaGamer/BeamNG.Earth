-- Working beside hwTraffic (DeRamp/beamng-earth-traffic, "Realistic Highway Traffic for BeamNG.Earth"; its author
-- agreed to the two running together, 2026-12-05). What it does that touches this mod (its 0.10 source):
--   * on its highways it drives cars of its own (its pool: real.byVid / real.byTrailer), out of the game's traffic;
--   * the game's traffic stays on every other road (worldtraffic.lua), with a share of a physics budget it sets
--     (setActiveAmount); a game car on one of its highways, or one over that budget, it "parks": out of the game's
--     list and pool, switched off (worldtraffic.parked), and gives it back later off its highways (insertTraffic,
--     setActive(1), forceTeleport).
-- So this mod (a) lets its forceTeleport calls through the no-pop-out guard (a parked car handed back is to go where
-- the game puts it), (b) leaves a mod car it parked alone (no "still up in the air" retries, deletes, new spawns)
-- and spawns no new mod car while its budget is full (each would only be parked), (c) unloads its own in-car
-- helpers from a car that went over to it, and (d) sends a mod car that landed on one of its highways, unseen,
-- somewhere else before it is parked there (onItsHighway).
-- Since its 0.12 it has its own side of this (hwTraffic/tdscompat.lua): it leaves this mod's mod cars alone, hands a
-- parked car back only out of sight, and clears _tdsRunYellow in a car it takes. Since 0.12.1 its soft bodies drive in
-- the game's traffic AI mode (realDrive 'traffic', its default), so anything of this mod left in such a car would drive
-- it too: its issue #117, "Traffic Driver Styles takes over our pool cars". So (e) a car of its pool or parked by it is
-- never one of this mod's drivers, also while it stays in the game's list (its takeoverMode 'protect'), and a car that
-- goes over to it is handed over clean (trafficDriverStyles.lua handOver: every in-car helper and the push wrapper out,
-- no AI command that would undo its own).
-- All reads are guarded: nothing changes without hwTraffic, nor with it switched off.
local H = {}

local function loaded(name) return package.loaded['hwTraffic/' .. name] end

-- Is hwTraffic loaded and switched on?
function H.on()
  local main = rawget(_G, 'hwTraffic_main')
  if type(main) ~= 'table' then return false end
  if type(main.isEnabled) == 'function' then
    local ok, on = pcall(main.isEnabled)
    return ok and on == true
  end
  return true
end

-- (its "ours" build) a car it just set down in place of one of its far cars he caught up (worldtraffic.handOver, within
-- `within` s): put where he already saw a car, at that car's speed; not one of the game's respawns
function H.justSetDown(id, within)
  local wt, w = loaded('worldtraffic'), loaded('world')
  if type(wt) ~= 'table' or type(wt.setDown) ~= 'table' or not wt.setDown[id] then return false end
  if type(w) ~= 'table' or type(w.now) ~= 'function' then return false end
  local ok, t = pcall(w.now)
  return ok and type(t) == 'number' and t - wt.setDown[id] < (within or 3)
end

-- One of its own cars (its pool, a semi's trailer)?
function H.owns(id)
  local r = loaded('real')
  return type(r) == 'table' and ((type(r.byVid) == 'table' and r.byVid[id] ~= nil)
    or (type(r.byTrailer) == 'table' and r.byTrailer[id] ~= nil)) or false
end

-- A game car it parked (switched off, out of the game's list, to be handed back)?
function H.parked(id)
  local w = loaded('worldtraffic')
  return type(w) == 'table' and type(w.parked) == 'table' and w.parked[id] == true or false
end

-- Its or parked by it: not ours to touch
function H.taken(id)
  return H.on() and (H.owns(id) or H.parked(id)) or false
end

-- Room for one more active game car in its budget (true without hwTraffic, or while it does not share the roads)
function H.room()
  if not H.on() then return true end
  local w = loaded('worldtraffic')
  if type(w) ~= 'table' or w.state ~= 'on' then return true end
  local target, active = tonumber(w.target), tonumber(w.active)
  if not (target and active) then return true end
  return active < target
end

-- Is (x, y), heading (hx, hy), on one of its highways, as it reads one when it parks a game car there? (its own pure
-- test, worldtraffic.onHighway, on the corridor it runs now: only while it has one loaded round the player, as it parks
-- only then)
function H.onItsHighway(x, y, hx, hy)
  if not H.on() then return false end
  local w = loaded('worldtraffic')
  if type(w) ~= 'table' or type(w.onHighway) ~= 'function' or type(w.W) ~= 'table' or not w.W.cor then return false end
  local ok, cw = pcall(w.onHighway, w.W.cor, x, y, hx, hy)
  return ok and cw ~= nil or false
end

-- Was the function running now called from hwTraffic's code? (its source path; a few levels up, through pcall)
function H.calledByIt(level)
  if not (debug and debug.getinfo) then return false end
  for l = (level or 3), (level or 3) + 5 do
    local ok, info = pcall(debug.getinfo, l, 'S')
    if not ok or not info then return false end
    if type(info.source) == 'string' and info.source:find('hwTraffic', 1, true) then return true end
  end
  return false
end

-- For the log and the window: its state in a few words
function H.summary()
  if not rawget(_G, 'hwTraffic_main') then return nil end
  local w = loaded('worldtraffic')
  local r = loaded('real')
  local nPool = type(r) == 'table' and type(r.pool) == 'table' and #r.pool or 0
  local nParked = 0
  if type(w) == 'table' and type(w.parked) == 'table' then for _ in pairs(w.parked) do nParked = nParked + 1 end end
  return { on = H.on(), world = type(w) == 'table' and w.state or nil, target = type(w) == 'table' and w.target or nil,
    active = type(w) == 'table' and w.active or nil, pool = nPool, parked = nParked }
end

-- Its model cars (drawn only: no body, no collision, not in map.objects) near (px, py), into objs as
-- { pos, vel, hwModel = true } keyed by a negative id (never a vehicle's). 2026-12-12, P-176 at night: our cars pulled
-- out to pass into its oncoming model cars, which they never saw. Its soft-body cars ("real") are in map.objects already.
H.MODEL_KEY = -1000000
H.MODEL_R_M = 700
function H.addModelCars(objs, px, py, r)
  if not H.on() then return 0 end
  local main = rawget(_G, 'hwTraffic_main')
  local S = type(main) == 'table' and main.S
  if not (type(S) == 'table' and type(S.cor) == 'table' and type(S.W) == 'table' and type(S.W.mic) == 'table'
    and type(main.poseOf) == 'function') then return 0 end
  r = r or H.MODEL_R_M
  local n = 0
  for _, cwId in ipairs(S.cor.order or {}) do
    local ms = S.W.mic[cwId]
    for _, c in ipairs(ms and ms.cars or {}) do
      if c.tier ~= 'real' and c.tier ~= 'player' and not c.removed and (c.camD or 0) < r * 1.5 then
        local ok, x, y, z, dx, dy = pcall(main.poseOf, c)
        if ok and x and dx and (x - px) ^ 2 + (y - py) ^ 2 < r * r then
          local v = tonumber(c.v) or 0
          objs[H.MODEL_KEY - (tonumber(c.id) or n)] = { pos = { x = x, y = y, z = z or 0 },
            vel = { x = dx * v, y = dy * v, z = 0 }, hwModel = true }
          n = n + 1
        end
      end
    end
  end
  return n
end

return H
