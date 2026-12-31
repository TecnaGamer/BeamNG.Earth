-- Traffic Driver Styles: the pure part (no game calls), so the tests run it under plain Lua.
--
-- Every traffic driver gets a style when the car spawns (and again at each respawn):
--   calm      keeps to the limit, some a little under it ("тупит");
--   normal    a few km/h over it, up to just under the usual tolerance (+19 km/h);
--   reckless  no cap at all: as fast as the car, the road's bends and the cars ahead let it.
-- The cap only ever limits: the game's AI still brakes for bends, junctions, traffic lights and the cars ahead.
local S = {}

S.KMH = 3.6
S.TOWN_KMH = 60          -- a limit under this is a town street (the street offsets), from it up a road

S.DEFAULTS = {
  on = true,
  labels = false,        -- the style and the cap over every traffic car near the camera
  lookahead = true,      -- slow down before a lower limit ahead, not after the sign
  weather = true,        -- calm and normal drivers slower in rain and snow (BeamNG.Earth's weather)
  takeOverEarth = true,  -- switch BeamNG.Earth's own speeding traffic off while this mod drives
  log = false,           -- the traffic logger (trafficDriverStyles/log_*.jsonl in the user folder; off when built into
                         -- BeamNG.Earth: the window turns it on for a report)
  -- BeamNG.Earth's traffic, tuned (S.EARTH_TUNING): the AI's road graph a little past the loaded ground, so it does not
  -- brake for a dead end there and turn round across the road; the respawned cars farther from the player
  earthTuning = true,
  noPopOut = true,       -- a car the player sees is not respawned (taken away) for up to S.POP.MAX_DEFER_S
  launch = true,         -- a respawned car starts at its style's speed, not crawling up from a standstill
  matchCars = true,      -- the style picked by the car: a hot car mostly gets a reckless driver, a heavy one a calm one
  hud = true,            -- the road's speed limit as a sign on the screen, the distance to a camera ahead under it
  runYellow = true,      -- reckless drivers run yellow lights (red lights and stop signs they keep to)
  lanes = true,          -- two or more lanes one way: reckless drivers pass slow cars on either side
  overtake = true,       -- one lane each way: reckless drivers pass slow cars on the oncoming lane when it is clear
  cameras = true,        -- real speed cameras (OpenStreetMap, the bundled file, read offline): traffic slows for them
  cameraWarn = true,     -- ... and the player is told of one ahead
  modCars = false,       -- installed mod cars join the traffic (modcars.lua), at most modCarsMax of them
  modCarsMax = 3,
  hwSemis = true,        -- hwTraffic's one-vehicle semis in the traffic, while that mod is installed (modcars.lua SEMI_*)
  hwSemisMax = 2,
  modCarsBad = {},       -- mod car models left out: they "crash" standing right after every spawn (modcars.lua SPAWN_CRASH_*)
  byCountry = true,      -- the shares and how far over the limit by the country (S.COUNTRY; BeamNG.Earth only)
  autobahn = true,       -- Germany: no limit on motorways with none posted (S.openRoad)
  topSpeed = true,       -- the game's simplified cars: more power past 90 km/h (lua/vehicle/.../topSpeed.lua)
  mpLocalTraffic = false, -- BeamMP: the traffic and parked cars this player's game spawns not sent to the server (off: shared)
  parked = true,         -- BeamNG.Earth's parked cars standing in a driving lane put elsewhere (parked.lua)
  obstacles = true,
  noRobotVans = true,    -- simple_traffic's robot delivery vans (Careful-Bot) swapped out on fast roads (S.offFastRoads)      -- invisible obstacles on the road ahead of traffic (BeamNG.Earth's stale tree collision): obstacles.lua
  shares = { calm = 30, normal = 55, reckless = 15 },
  calm = { under = { 0, 6 }, aggression = { 0.25, 0.33 } },              -- % under the limit
  normal = { overRoad = { 4, 19 }, overTown = { 3, 12 }, aggression = { 0.33, 0.50 } },   -- km/h over it
  -- (0.8-1.0 swerved hard: in game 2026-11-29 8:02; 0.65-0.85 still left a 464 hp ETK KC6 at 0.72 braking from 122
  -- to 36 km/h into a bend sideways, and the player hit it, in game 2026-11-30 22:48: the AI takes it as the share of
  -- the tyres' grip it uses. No cap on the straight all the same.)
  reckless = { aggression = { 0.55, 0.72 } },
}

-- BeamNG.Earth's navgraph values set while earthTuning is on (its own back when off). From the traffic log of
-- 2026-11-29: the graph is the loaded ground only (~450 m), so the AI braked for its end and turned round, and Earth
-- respawned every car every 10-30 s 130-250 m from the player, an oncoming one 120 m ahead launched at 75 km/h.
--   HALO_M / FAST_HALO_M  the graph kept this far past the ground for the AI's planning (Earth's own fix for
--                         GitHub #279 / #855, off by default there for ~5 % FPS)
--   RESPAWN_M             a respawned car this far behind the camera (Earth: 60-300)
--   AHEAD_M               ... or ahead of a fast player (Earth: 100-200; capped at the ground's edge by Earth itself)
--   ONCOMING_M            ... or oncoming ahead on the other carriageway (Earth: 230, 170, 290; inside the ground only)
--   LAUNCH_SHARE          a respawned car launched at this share of its road's AI speed (Earth: 0.9)
S.EARTH_TUNING = {
  LAUNCH_SHARE = 1.0,
  HALO_M = 300,
  FAST_HALO_M = 650,
  RESPAWN_M = { 120, 300 },
  AHEAD_M = { 180, 300 },
  ONCOMING_M = { 320, 270, 370 },
}

-- How far ahead BeamNG.Earth puts a car back for a player faster than the traffic (navgraph.AHEAD_M, min / max): the
-- player's closing speed on the traffic (AHEAD_TRAFFIC_MS) times AHEAD_LEAD_S, never under EARTH_TUNING's AHEAD_M. At
-- 236 km/h a car put back 258 m ahead, launched and braking for a bend, was hit 5 s later (in game 2026-11-30 22:48).
-- (BeamNG.Earth caps the far end by its loaded ground, and with no room puts the car behind instead.)
S.AHEAD_TRAFFIC_MS = 25
S.AHEAD_LEAD_S = { 7, 11 }
function S.aheadM(playerMs)
  local base = S.EARTH_TUNING.AHEAD_M
  local closing = math.max(0, (tonumber(playerMs) or 0) - S.AHEAD_TRAFFIC_MS)
  return { math.max(base[1], math.floor(closing * S.AHEAD_LEAD_S[1])), math.max(base[2], math.floor(closing * S.AHEAD_LEAD_S[2])) }
end

-- The on-screen speed sign drawn as the country's (ISO code): 'us' (a white "SPEED LIMIT" board), 'ca' ("MAXIMUM"),
-- 'jp' (red ring, blue figures), 'yellow' (Sweden, Finland, Iceland: a yellow disc), else 'vienna' (red ring, white
-- disc, black figures: most of the world).
S.SIGN_STYLES = { US = 'us', PR = 'us', CA = 'ca', JP = 'jp', SE = 'yellow', FI = 'yellow', IS = 'yellow' }
function S.signStyle(cc)
  return type(cc) == 'string' and S.SIGN_STYLES[cc:upper()] or 'vienna'
end

-- The stock AI's patience (ai.lua parameters.trafficWaitTime, 2 s): the longest wait at a junction with others about,
-- and, doubled, how long it stands blocked by a car facing it before it plans the other way and turns round. A D-Series
-- stopped part way into a left turn while the oncoming cars went by, gave up after 4 s and turned round in three goes
-- across the road in front of the player, bumping the car behind (in game 2026-12-01 14:44). 5 s: turned round only
-- after 10 s blocked. Sent with every speed command (a change of AI mode puts the stock value back).
S.TRAFFIC_WAIT_S = 5
S.WAIT_CMD = string.format(' ai.setParameters({trafficWaitTime = %d})', S.TRAFFIC_WAIT_S)

-- A car just put back with one coming up behind it in its lane (reaching it within FLEE_S of closing, FLEE_M at
-- least): launched at once (FLEE_AFTER_S after it is placed) at that one's speed, up to FLEE_MAX_MS.
S.FLEE_S = 4
S.FLEE_M = 15
S.FLEE_MIN_CLOSING_MS = 3
S.FLEE_SIDE_M = 2.5
S.FLEE_AFTER_S = 0.15
S.FLEE_MAX_MS = 36
-- (one "doing" more than FLEE_REAL_MAX_MS is a car just put somewhere else: the traffic data's velocity of a teleported
-- car is its jump; flees "from" 37,000-149,000 km/h were in the logs of 2026-12-02)
S.FLEE_REAL_MAX_MS = 90
-- (a weak car, under FLEE_WEAK_HPT hp a tonne, is not pushed past its own start speed: a 2.4 t H-Series van pushed toward
-- 130 km/h in front of the player at 190 reached 84, swung 12 degrees either side of its lane and was run into, in game
-- 2026-12-02 22:14; vans, pickups and slow sedans of 51-102 hp/t swung most after a launch)
S.FLEE_WEAK_HPT = 100
-- Pure: one dist m behind doing v (along the way), the car doing myV: does it reach the car soon?
function S.fleeFrom(dist, v, myV)
  v = tonumber(v) or 0
  if v > S.FLEE_REAL_MAX_MS then return false end
  local closing = v - (tonumber(myV) or 0)
  return closing >= S.FLEE_MIN_CLOSING_MS and dist < S.FLEE_M + closing * S.FLEE_S
end
-- A car the game put back ahead of the player, in his way, that he reaches within TOO_CLOSE_S of his closing (TOO_CLOSE_MIN_
-- CLOSING_MS or more): put back again farther away, at least TOO_CLOSE_FAR_S of his closing. The game puts a respawn
-- 120-250 m ahead and nearly standing (2-5 m/s on a 50 road, gameplay/traffic.lua respawnSpeed) as if he drove the limit:
-- at 155 km/h on a 50 road he ran into one 4 s after it was put 222 m ahead of him, standing at a junction (no launch
-- there), in game 2026-12-09.
S.TOO_CLOSE_S = 8
S.TOO_CLOSE_MIN_CLOSING_MS = 12
S.TOO_CLOSE_SIDE_M = 6
S.TOO_CLOSE_FAR_S = 14
S.TOO_CLOSE_MAX_AGE_S = 1.5
S.TOO_CLOSE_SEEN_S = 4         -- (one he sees already only when he is there within this)
-- Pure: the player dist m behind doing v along the way, the car doing myV: too close? -> his closing (m/s) | nil
function S.tooCloseAhead(dist, v, myV)
  v = tonumber(v) or 0
  if v > S.FLEE_REAL_MAX_MS or not dist or dist < 0 then return nil end
  local closing = v - (tonumber(myV) or 0)
  if closing >= S.TOO_CLOSE_MIN_CLOSING_MS and dist < closing * S.TOO_CLOSE_S then return closing end
  return nil
end
-- Pure: the search distances (min, max) of the second put-back for a closing of `closing` m/s
function S.tooCloseFar(closing)
  local lo = math.max(250, (tonumber(closing) or 0) * S.TOO_CLOSE_FAR_S)
  return lo, math.min(1600, lo * 2)
end
-- Pure: a flee launch target: the one behind's speed (FLEE_MAX_MS at most), not under its own start speed; a weak car
-- (hp, kg known, under FLEE_WEAK_HPT) its own start speed only
function S.fleeTarget(own, flee, hp, kg)
  hp, kg = tonumber(hp), tonumber(kg)
  if hp and kg and kg > 0 and hp / (kg / 1000) < S.FLEE_WEAK_HPT and own then return own end
  return math.max(own or 0, math.min(tonumber(flee) or 0, S.FLEE_MAX_MS))
end

S.ORDER = { 'calm', 'normal', 'reckless' }

-- What the settings file keeps: the window's switches and the shares. The ranges stay the mod's (a saved copy of them
-- kept the old reckless aggression after an update: the log of 2026-11-29 8:07).
S.SAVED_KEYS = { 'on', 'labels', 'lookahead', 'weather', 'takeOverEarth', 'log', 'earthTuning', 'noPopOut', 'launch',
                 'cameras', 'cameraWarn', 'matchCars', 'lanes', 'overtake', 'hud', 'runYellow', 'modCars', 'modCarsMax', 'modCarsBad', 'hwSemis', 'hwSemisMax',
                 'obstacles', 'mpLocalTraffic', 'byCountry', 'autobahn', 'topSpeed', 'parked', 'shares' }

-- A car is "seen" (not to be taken away in front of the player): within VIEW_M of the camera, within VIEW_COS of its
-- forward direction (cos 70 degrees), not behind a building (a ray from the camera hits nothing before it). Kept at
-- most MAX_DEFER_S (it may be heading off the loaded ground: let it go then).
-- With BeamNG.Earth's loaded ground known (terrainpatch.block(): its box), a seen car is kept as long as it is more
-- than EDGE_M inside it (the log of 8:18: a car pacing the player 250 m ahead sat at the ground's edge, Earth asked to
-- respawn it every half second and it went after MAX_DEFER_S right in front of the player; the ground moves on with
-- the player, so it is usually inside again soon). Without the box: MAX_DEFER_S.
-- NEAR_M: closer than this a car is always seen (a ray grazing the road or a slope read a car 7 m in front as hidden,
-- log of 8:30). EDGE_SLOW_M: a seen car this close to the ground's edge and heading for it slows below the player's
-- speed (the player catches up, the ground moves on with the player, the car stays: in the log of 8:30 cars pacing
-- the player 250-340 m ahead reached the edge within a second of being held and went in front of the player).
S.POP = { VIEW_M = 350, KEEP_M = 600, VIEW_COS = 0.34, MAX_DEFER_S = 8, OCCLUDE_M = 15, EDGE_M = 15, NEAR_M = 80,
          EDGE_SLOW_M = 90, EDGE_CRAWL_M = 30, SLOWER_MS = 4, CRAWL_MS = 2 }

-- Pure: the cap (m/s) for a car edge m inside the ground, heading out of it (outward: the cosine of its way with the
-- way out, > 0 heading out), the player at playerMs, the car dPlayer m from the player on a road limited to limit.
-- nil: no edge cap. Only for a car near the player (EDGE_NEAR_PLAYER_M: farther, a car taken away at the edge is
-- hardly seen), and never under EDGE_FLOOR of the limit: the crawl to 2 m/s it was made a rolling road block of
-- cars at 17-47 km/h on a 100 road, 160-200 m in front of a player doing 53 (in game 2026-11-29 11:31).
S.POP.EDGE_NEAR_PLAYER_M = 150
S.POP.EDGE_FLOOR = 0.6
function S.edgeCap(edge, outward, playerMs, dPlayer, limit)
  if not edge or edge > S.POP.EDGE_SLOW_M or not outward or outward <= 0.2 then return nil end
  if dPlayer and dPlayer > S.POP.EDGE_NEAR_PLAYER_M then return nil end
  local floor = (tonumber(limit) or 0) * S.POP.EDGE_FLOOR
  local slower = math.max(S.POP.CRAWL_MS, (tonumber(playerMs) or 0) - S.POP.SLOWER_MS)
  -- (from the player's speed less a little at EDGE_SLOW_M down to a crawl at EDGE_CRAWL_M; the floor over both)
  local u = math.max(0, (edge - S.POP.EDGE_CRAWL_M) / (S.POP.EDGE_SLOW_M - S.POP.EDGE_CRAWL_M))
  return math.max(floor, S.POP.CRAWL_MS + (slower - S.POP.CRAWL_MS) * u)
end

-- Pure: the way out of box b nearest a point (unit x, y).
function S.outOf(b, x, y)
  local dW, dE, dS, dN = x - b[1], b[3] - x, y - b[2], b[4] - y
  local m = math.min(dW, dE, dS, dN)
  if m == dW then return -1, 0 elseif m == dE then return 1, 0 elseif m == dS then return 0, -1 end
  return 0, 1
end

-- Pure: the number on the sign for a limit (m/s): km/h to the unit, mph rounded to 5. nil: none.
function S.signNumber(ms, mph)
  ms = tonumber(ms)
  if not ms or ms <= 0 or ms == math.huge then return nil end
  if mph then return math.floor(ms * 2.23694 / 5 + 0.5) * 5 end
  return math.floor(ms * 3.6 + 0.5)
end

-- Pure: the line under the sign for a camera d m ahead ("CAM 350 m", "CAM 1.2 km"); nil: none.
function S.cameraLine(d)
  d = tonumber(d)
  if not d or d < 0 then return nil end
  if d >= 1000 then return string.format('CAM %.1f km', d / 1000) end
  return string.format('CAM %d m', math.floor(d / 10 + 0.5) * 10)
end

-- Pure: how far (m) the point is inside box { x0, y0, x1, y1 } (negative: outside).
function S.edgeDist(b, x, y)
  return math.min(x - b[1], b[3] - x, y - b[2], b[4] - y)
end

-- Pure: hold a seen car's respawn back? edge: its distance inside the ground (nil: not known); heldS: how long held.
function S.holdPop(seen, edge, heldS)
  if not seen then return false end
  if edge then return edge > S.POP.EDGE_M end
  return heldS < S.POP.MAX_DEFER_S
end

-- Pure: is a car at p seen from a camera at c looking along f (unit)? occludedAt: the distance a ray towards it hit
-- something static (nil: nothing / no ray). -> seen, distance
-- AROUND_M: closer than this to the camera a car counts as seen whichever way the camera looks (beside the car, in the
-- side window or the mirror, at 90 degrees or more off the camera's way: "cars go in view in the next lane, 2 m away",
-- the user 2026-11-29). playerD: its distance to the player's car (nil: not known): within AROUND_PLAYER_M, seen too.
S.POP.AROUND_M = 80
S.POP.AROUND_PLAYER_M = 60
function S.seen(c, f, p, occludedAt, playerD, far)
  local dx, dy, dz = p.x - c.x, p.y - c.y, (p.z or 0) - (c.z or 0)
  local d = math.sqrt(dx * dx + dy * dy + dz * dz)
  if d <= S.POP.AROUND_M or (playerD and playerD <= S.POP.AROUND_PLAYER_M) then return true, d end
  if d > (far or S.POP.VIEW_M) then return false, d end
  if (dx * f.x + dy * f.y + dz * (f.z or 0)) / d < S.POP.VIEW_COS then return false, d end
  if occludedAt and occludedAt < d - S.POP.OCCLUDE_M then return false, d end
  return true, d
end

-- The speed (m/s) a respawned car is pushed on to: its cap, never over the road's limit (whatever its style: the push
-- is instant, past the AI's own speed planning; a reckless one pushed to 135 km/h ran off the road at the next bend
-- and stood across it in front of the player, in game 2026-11-29 8:58). Over the limit the AI speeds up by itself,
-- braking for the bends ahead. nil: none (no limit known). At most 80 m/s.
S.LAUNCH_ALIGN = 0.94          -- the car along its road (|cos|), as BeamNG.Earth's own launch
S.LAUNCH_JUNCTION_M = 20       -- ... and not this close to a junction
S.LAUNCH_BEND_M = 150          -- ... nor with a bend over LAUNCH_BEND_DEG this far ahead
S.LAUNCH_BEND_DEG = 20
S.LAUNCH_AHEAD_M = 120         -- ... and no faster than a car ahead in its lane this close
-- ... and before a bend not left at a standstill (in town 11 % of the respawned cars crawled off from 0 to 25-30 km/h, a
-- tester's "cars don't spawn at road speed", 2026-12-03): pushed softly instead, before a bend to LAUNCH_SOFT_BEND_MS (a
-- bend of LAUNCH_BEND_DEG) down to LAUNCH_SOFT_SHARP_MS (LAUNCH_SOFT_SHARP_DEG and over), speeds the AI takes such a
-- bend at. Never near a junction (as BeamNG.Earth's own launch, none within LAUNCH_JUNCTION_M): a push there takes no
-- account of a red light, a stop line or a crossing blocked by other cars, so a car put back there starts from standing.
S.LAUNCH_SOFT_BEND_MS = 15        -- 54 km/h
S.LAUNCH_SOFT_SHARP_MS = 8.3
S.LAUNCH_SOFT_SHARP_DEG = 90
-- BeamNG.Earth's own launch (0.4 s after the respawn, to 90 % of the limit) looks at no car ahead: put back 20 m behind a
-- mod car respawned in the same second (its push capped at 14 m/s, modcars.lua), a stock van was at 31 m/s a second later
-- and ran into it; 33 of 49 crashes in game 2026-12-03 were such pairs. So every push of a car just respawned is capped
-- in its vehicle Lua (_tdsPushCap) by the car ahead in its lane: that one's speed (a mod car not launched yet: the 14 m/s
-- it gets) plus the gap past PUSHCAP_GAP_M closed in PUSHCAP_CLOSE_S; under PUSHCAP_MIN_MS: no push at all.
S.PUSHCAP_AHEAD_M = 100
S.PUSHCAP_SIDE_M = 2.2         -- (the same lane: the next one is 3-3.7 m off)
S.PUSHCAP_GAP_M = 12
S.PUSHCAP_CLOSE_S = 4
S.PUSHCAP_MIN_MS = 3
S.PUSHCAP_SANE_MS = 100       -- (a speed above it is no car's: a respawn jump read as speed, 06.12: 866774 km/h)
-- The stop line: a car stops at the plan node nearest the signal's position, which can be past it (the first car of a
-- queue 2.1-2.3 m past, in game 2026-12-06); the position its AI reads is moved back this far (sighook.lua).
S.STOP_BACK_M = 3
-- Pure: the push cap (m/s) for a car with one along m ahead in its lane going vAhead m/s (0 when to stay standing).
function S.pushCap(along, vAhead)
  local c = math.max(0, tonumber(vAhead) or 0) + math.max(0, (tonumber(along) or 0) - S.PUSHCAP_GAP_M) / S.PUSHCAP_CLOSE_S
  return c < S.PUSHCAP_MIN_MS and 0 or c
end
S.LAUNCH_OVER = 1.10           -- at most this share of the limit (the user, 2026-11-29: "a little more speed")
-- A reckless driver starts at LAUNCH_OVER_RECKLESS of the limit (at most LAUNCH_RECKLESS_MAX): at 110 on a 100 road it
-- was still working its way up when respawned again (13 s after its respawn on the median; 99-110 km/h on the median,
-- 150 seen once: the user, 2026-11-29 13:40).
-- (1.35 until 2026-11-30: pushed from BeamNG.Earth's own launch speed on up to 135 km/h, two ETK coupes swayed, one
-- braked sideways into a bend, the other into the guard rail, and the player hit both, 22:48 and 23:08; past 1.15 the
-- reckless driver speeds up by itself, it has no cap)
S.LAUNCH_OVER_RECKLESS = 1.15
S.LAUNCH_RECKLESS_MAX = 45     -- (162 km/h)
-- On a road limited to LAUNCH_PACE_MS or more a reckless one going the player's way starts at his speed at least: put on a
-- 90 road at 103 it needed 25 s more to 130, and a player at a steady 170 left them all behind (2026-12-30).
S.LAUNCH_PACE_MS = 22          -- (79 km/h)
-- A one-way road limited to SLIP_MS or more: only slip roads join it, a car near one is launched as well (7 of the 9 that
-- came slow in 20 min on the M-12 stood within 20 m of one).
S.SLIP_MS = 22
function S.slipRoad(e) return type(e) == 'table' and e.oneWay == true and (tonumber(e.speedLimit) or 0) >= S.SLIP_MS end
-- Pure: the soft launch's cap (m/s) before a bend of bendDeg degrees; nil: none (a straight road: the full launch).
-- (near a junction there is no launch at all: tryLaunch)
function S.softLaunch(bendDeg)
  local b = tonumber(bendDeg)
  if not (b and b > S.LAUNCH_BEND_DEG) then return nil end
  local r = math.min(1, (b - S.LAUNCH_BEND_DEG) / (S.LAUNCH_SOFT_SHARP_DEG - S.LAUNCH_BEND_DEG))
  return S.LAUNCH_SOFT_BEND_MS + (S.LAUNCH_SOFT_SHARP_MS - S.LAUNCH_SOFT_BEND_MS) * r
end
-- pace: the player's speed, the car facing his way (nil: not)
function S.launchSpeed(d, limit, cap, pace)
  limit = tonumber(limit)
  if not limit or limit <= 0 or limit == math.huge then return nil end
  if d and d.style == 'reckless' then
    local v = limit * S.LAUNCH_OVER_RECKLESS
    if pace and limit >= S.LAUNCH_PACE_MS then v = math.max(v, pace) end
    if cap then v = math.min(v, cap) end
    if v < 5 then return nil end
    return math.min(v, S.LAUNCH_RECKLESS_MAX)
  end
  local v = math.min(cap or limit * S.LAUNCH_OVER, limit * S.LAUNCH_OVER)
  if v < 5 then return nil end
  return math.min(v, 80)
end

local function clamp(x, a, b) return math.max(a, math.min(b, x)) end

local function lerp(r, u)
  if type(r) ~= 'table' then return tonumber(r) or 0 end
  return r[1] + (r[2] - r[1]) * u
end

-- Settings: the defaults with a saved table laid over them (only known keys of the right type). -> settings
function S.merge(saved)
  local function copy(d, s)
    local out = {}
    for k, v in pairs(d) do
      local sv = nil
      if type(s) == 'table' then sv = s[k] end      -- (not "s and s[k] or nil": a saved false would read as nil)
      if type(v) == 'table' then
        if #v == 2 and type(v[1]) == 'number' then        -- (a range)
          if type(sv) == 'table' and tonumber(sv[1]) and tonumber(sv[2]) then
            local a, b = tonumber(sv[1]), tonumber(sv[2])
            out[k] = { math.min(a, b), math.max(a, b) }
          else
            out[k] = { v[1], v[2] }
          end
        else
          out[k] = copy(v, sv)
        end
      elseif type(sv) == type(v) then
        out[k] = sv
      else
        out[k] = v
      end
    end
    return out
  end
  local keep = nil
  if type(saved) == 'table' then
    keep = {}
    for _, k in ipairs(S.SAVED_KEYS) do keep[k] = saved[k] end
  end
  local st = copy(S.DEFAULTS, keep)
  for _, k in ipairs(S.ORDER) do st.shares[k] = clamp(st.shares[k], 0, 100) end
  st.modCarsMax = math.floor(clamp(tonumber(st.modCarsMax) or S.DEFAULTS.modCarsMax, 1, 8))
  st.hwSemisMax = math.floor(clamp(tonumber(st.hwSemisMax) or S.DEFAULTS.hwSemisMax, 1, 4))
  return st
end

-- Which style a uniform draw u in [0, 1) falls in, by the shares (any scale; all zero: normal). -> style name
function S.pick(shares, u)
  local total = 0
  for _, k in ipairs(S.ORDER) do total = total + math.max(0, tonumber(shares[k]) or 0) end
  if total <= 0 then return 'normal' end
  local acc = 0
  for _, k in ipairs(S.ORDER) do
    acc = acc + math.max(0, tonumber(shares[k]) or 0) / total
    if u < acc then return k end
  end
  return S.ORDER[#S.ORDER]
end

-- The car's "hotness" 0..1 from the game's data of its configuration (info: Power hp, Weight kg, '0-100 km/h' s):
-- 0 up to 90 hp/t and 10 s to 100, 1 from 200 hp/t or 5 s. And its heaviness 0..1 (1800 kg -> 0, 3300 kg -> 1).
-- -> hot, heavy | nil (nothing known)
function S.carScore(info)
  if type(info) ~= 'table' then return nil end
  local power, weight, t100 = tonumber(info.Power), tonumber(info.Weight), tonumber(info['0-100 km/h'])
  if not (power or t100) then return nil end
  local hot = 0
  if power and weight and weight > 0 then hot = math.max(0, math.min(1, (power / weight * 1000 - 90) / 110)) end
  if t100 and t100 > 0 then hot = math.max(hot, math.max(0, math.min(1, (10 - t100) / 5))) end
  local heavy = weight and math.max(0, math.min(1, (weight - 1800) / 1500)) or 0
  return hot, heavy
end

-- Pure: does a configuration's name sound hot (sport, gt, rs, turbo, race, v8, kc6 ...)?
S.SPORTY_WORDS = { 'sport', 'gt', 'gtr', 'gts', 'rs', 'turbo', 'race', 'racing', 'v8', 'v10', 'v12', 'kc6', 'r', 'type_r',
                   'drift', 'rally', 'performance', 'hot', 'super', 'track', 'amg', 'supercar',
                   -- (mod cars with no figures of their own: their brand or name, rs4 / rs6 too)
                   'lamborghini', 'gallardo', 'ferrari', 'mclaren', 'porsche', 'bugatti', 'pagani', 'koenigsegg', 'xj220' }
function S.sportyName(name)
  if type(name) ~= 'string' then return false end
  for w in name:lower():gmatch('[^_%s%-%./()]+') do
    if w:match('^rs%d$') then return true end
    for _, s in ipairs(S.SPORTY_WORDS) do if w == s then return true end end
  end
  return false
end

-- The shares for a car: the window's shares weighted by it (a hot car: mostly reckless; a heavy one: mostly calm).
-- hot, heavy: S.carScore (nil: the shares as they are).
function S.carShares(shares, hot, heavy)
  if not hot then return shares end
  heavy = heavy or 0
  return {
    calm = (tonumber(shares.calm) or 0) * (1 - 0.8 * hot) * (1 + heavy),
    normal = (tonumber(shares.normal) or 0) * (1 - 0.5 * hot),
    reckless = (tonumber(shares.reckless) or 0) * (0.15 + 3.5 * hot * hot) * (1 - 0.8 * heavy),
  }
end

-- A share of the reckless drivers keep to the inner lane all the way, as all of them did before 2026-11-30 (the user:
-- "sometimes let them really drive in the left lane, as they do now, it adds some realism"); the rest keep right and
-- move in only to pass.
S.KEEP_LEFT_SHARE = 0.3
-- Each driver's place across a road of three lanes or more (0 the outer lane .. 1 the inner one, LN.keepLane): three
-- lanes: calm all in the outer one, normal 40 % outer / 60 % middle, reckless 2 / 3 middle, 1 / 3 inner (and the
-- keep-left ones); four: calm mostly outer, normal mostly the second, reckless second to inner; five and more spread
-- the same, the inner lane to the keep-left reckless ones and passing.
S.LANE_PREF = { calm = { 0, 0.3 }, normal = { 0.15, 0.6 }, reckless = { 0.4, 0.8 } }

-- How a country drives (ISO code), over the window's settings: shares, the window's calm / normal / reckless times
-- these; road and town, how far over the limit a normal driver goes (km/h; the settings' own ranges where left out).
-- Estimates: from BeamNG.Earth's own country profiles (speeding.lua), and from what each country fines (Russia and its
-- neighbours: nothing up to +20). A country not listed drives by the settings as they are.
S.COUNTRY = {}
do
  local function add(codes, shares, road, town)
    for cc in codes:gmatch('%a%a') do S.COUNTRY[cc] = { shares = shares, road = road, town = town } end
  end
  add('CH NO DK SG',       { 1.5, 1.0, 0.4 }, { 0, 7 }, { 0, 4 })       -- dear fines, dense checks
  add('SE FI IS NL AU NZ', { 1.3, 1.0, 0.5 }, { 1, 9 }, { 0, 5 })
  add('DE AT LU',          { 1.1, 1.0, 0.8 }, { 2, 13 }, { 1, 8 })
  add('JP',                { 1.4, 1.0, 0.4 }, { 8, 20 }, { 3, 10 })     -- everybody over the low limits, few race
  add('GB IE',             { 1.1, 1.0, 0.7 }, { 3, 14 }, { 1, 7 })
  add('FR ES BE CZ SK SI HU EE', { 1.0, 1.0, 1.0 }, { 3, 15 }, { 2, 10 })
  add('US CA',             { 0.9, 1.1, 0.9 }, { 7, 20 }, { 4, 13 })     -- "5 to 10 mph over"
  add('PL PT KR IL HR LT LV', { 0.9, 1.0, 1.2 }, { 5, 19 }, { 4, 14 })
  add('IT GR RO BG RS TR CY MT ME MK AL BA', { 0.7, 1.0, 1.5 }, { 6, 22 }, { 5, 16 })
  add('RU BY UA KZ MD KG UZ', { 0.8, 1.1, 1.4 }, { 10, 19 }, { 7, 18 })
  add('GE AM AZ',          { 0.6, 1.0, 1.9 }, { 8, 25 }, { 7, 20 })
  add('MX BR AR CO CL PE', { 0.8, 1.0, 1.4 }, { 5, 21 }, { 5, 16 })
  add('AE SA QA KW OM BH EG IR', { 0.6, 1.0, 1.9 }, { 8, 20 }, { 6, 18 })
end
-- Pure: a country's profile (nil: not known, or the switch off)
function S.country(st, cc)
  if st.byCountry == false or type(cc) ~= 'string' then return nil end
  return S.COUNTRY[cc:upper()]
end

-- Germany's motorways with no limit posted. BeamNG.Earth gives one the class's default, OPEN_KMH, as it does not pass
-- "maxspeed=none" on. Its graph tells that default from a mapped 120 only in bends (posted < 0: the default); on the
-- straight the two look the same, and it is taken for open: signed 120s are the rarer by far. (posted > 0: a sign.)
-- Not a ramp (one lane), not where the road's own bend holds the AI under OPEN_BEND_KMH.
S.OPEN_COUNTRY = { DE = true }
S.OPEN_KMH = 120
S.OPEN_BEND_KMH = 100
-- the speed there (km/h): 130 is the advised one; a car over OPEN_HEAVY_KG keeps to a truck's
S.OPEN = { calm = { 105, 130 }, normal = { 125, 170 }, heavy = { 82, 92 } }
S.OPEN_HEAVY_KG = 3500
-- Pure: is the road graph's edge e such a road?
function S.openRoad(e, cc)
  if type(e) ~= 'table' or type(cc) ~= 'string' or not S.OPEN_COUNTRY[cc:upper()] or not e.oneWay then return false end
  if type(e.lanes) == 'string' and #e.lanes < 2 then return false end
  local v, posted = tonumber(e.speedLimit), tonumber(e.posted)
  if posted and posted > 0 then return false end
  local legal = posted and posted < 0 and -posted or v
  if not legal or math.abs(legal * S.KMH - S.OPEN_KMH) > 0.5 then return false end
  return not v or v * S.KMH >= S.OPEN_BEND_KMH
end

-- Buses, coaches and trucks: never a reckless driver, the outer lane, and no faster than HEAVY_KMH, whatever the limit
-- (seen 2026-12-28: a bus doing 150: a 13 m coach of the agent_traffic packs, which give no weight, drew a
-- reckless driver that keeps to the left lane).
S.HEAVY_LEN_M = 7
S.HEAVY_KMH = { 82, 98 }
-- Pure: a heavy one? len: its length (m), info: its configuration's figures
function S.isHeavy(len, info)
  return (tonumber(len) or 0) >= S.HEAVY_LEN_M or type(info) == 'table' and (tonumber(info.Weight) or 0) > S.OPEN_HEAVY_KG
end

-- A driver: { style, aggression, under (share), overRoad, overTown (m/s) } from the settings and a random function
-- rnd() -> [0, 1); car: the configuration's info (S.carScore; nil: the shares as they are, or st.matchCars off);
-- big: its length (m, S.isHeavy; nil: not known). cc: the country (S.COUNTRY; nil: none known). open: its speed on an open autobahn (m/s), in Germany only.
function S.driver(st, rnd, car, cc, big)
  local shares = st.shares
  local heavy = S.isHeavy(big, car)
  local land = S.country(st, cc)
  if land then
    shares = {}
    for i, k in ipairs(S.ORDER) do shares[k] = (tonumber(st.shares[k]) or 0) * land.shares[i] end
  end
  if st.matchCars ~= false and car then shares = S.carShares(shares, S.carScore(car)) end
  if heavy then
    local calm, normal = tonumber(shares.calm) or 0, tonumber(shares.normal) or 0
    shares = { calm = calm, normal = calm + normal > 0 and normal or 1, reckless = 0 }
  end
  local style = S.pick(shares, rnd())
  local p = st[style]
  local d = { style = style, aggression = lerp(p.aggression, rnd()) }
  if style == 'calm' then
    d.under = lerp(p.under, rnd()) / 100
  elseif style == 'normal' then
    d.overRoad = lerp(land and land.road or p.overRoad, rnd()) / S.KMH
    d.overTown = lerp(land and land.town or p.overTown, rnd()) / S.KMH
  elseif style == 'reckless' then
    d.keepLeft = rnd() < S.KEEP_LEFT_SHARE    -- (LN.keepLane: the inner lane all the way, not only to pass)
  end
  d.lanePref = d.keepLeft and 1 or lerp(S.LANE_PREF[style], rnd())
  if style ~= 'reckless' and type(cc) == 'string' and S.OPEN_COUNTRY[cc:upper()] then
    d.open = lerp(heavy and S.OPEN.heavy or S.OPEN[style], rnd()) / S.KMH
  end
  if heavy then d.heavy, d.top, d.lanePref = true, lerp(S.HEAVY_KMH, rnd()) / S.KMH, 0 end
  return d
end

-- A driver in a car-following model's terms (IDM and MOBIL lane changes), for traffic another mod draws and drives
-- (hwTraffic, API.md): the same calm, normal and reckless drivers at every distance.
--   v0f         desired speed as a share of the posted limit: calm the share it keeps under, normal its km/h over at
--               MODEL_REF_KMH, reckless from its aggression (MODEL.reckless.over)
--   T           time gap factor, on the model's own gap
--   politeness  MOBIL politeness (0 selfish .. 0.5 courteous)
--   openV       m/s on a road with no limit (S.openRoad): the driver's own there, a reckless one 165-210 km/h
--   keepRight   pull toward the outer lane (m/s^2 of the model's lane-change gain; negative: the inner lane)
S.MODEL = {
  calm = { T = 1.25, politeness = 0.5, keepRight = 0.3 },
  normal = { T = 1.0, politeness = 0.3, keepRight = 0.1 },
  reckless = { T = 0.7, politeness = 0.05, keepRight = 0, keepLeft = -0.2, over = { 1.15, 1.30 }, open = { 165, 210 } },
}
S.MODEL_REF_KMH = 100

-- d: S.driver's table -> { v0f, T, politeness, keepRight } (nil for no driver)
function S.model(d)
  if type(d) ~= 'table' then return nil end
  local m = S.MODEL[d.style]
  if not m then return nil end
  local v0f, openV
  if d.style == 'calm' then
    v0f = 1 - (tonumber(d.under) or 0)
  elseif d.style == 'normal' then
    v0f = 1 + (tonumber(d.overRoad) or 0) * S.KMH / S.MODEL_REF_KMH
  else
    local a = S.DEFAULTS.reckless.aggression
    local u = clamp(((tonumber(d.aggression) or a[1]) - a[1]) / math.max(1e-6, a[2] - a[1]), 0, 1)
    v0f = lerp(m.over, u)
    openV = lerp(m.open, u) / S.KMH
  end
  openV = openV or d.open or lerp(S.OPEN[d.style], 0.5) / S.KMH
  return { v0f = v0f, T = m.T, politeness = m.politeness, keepRight = d.keepLeft and m.keepLeft or m.keepRight,
    openV = openV }
end

-- The weather's factor on the calm and normal drivers' cap: rain and snow 0..1. -> 0.6..1
function S.weatherFactor(rain, snow)
  return clamp(1 - 0.15 * (tonumber(rain) or 0) - 0.30 * (tonumber(snow) or 0), 0.6, 1)
end

-- A driver's cap (m/s) on a road whose limit is limit (m/s); nil: no cap (reckless) or no limit known.
-- open: the road has no limit posted (S.openRoad): the driver's own speed there.
function S.cap(d, limit, wf, open)
  if d.style == 'reckless' then return nil end
  limit = tonumber(limit)
  if not limit or limit <= 0 or limit == math.huge then return nil end
  local c
  if open and S.OPEN[d.style] then
    c = d.open or lerp(S.OPEN[d.style], 0.5) / S.KMH
  elseif d.style == 'calm' then
    c = limit * (1 - (d.under or 0))
  else
    c = limit + ((limit * S.KMH < S.TOWN_KMH) and (d.overTown or 0) or (d.overRoad or 0))
  end
  if d.top then c = math.min(c, d.top) end
  return math.max(2, c * (wf or 1))
end

-- How the driver slows for a lower cap ahead: braking (m/s^2), and the metres past the sign by which it is reached
-- (a calm driver is down to it at the sign, a normal one a little after it).
S.BRAKE = { calm = 1.6, normal = 2.4 }
S.LATE_M = { calm = -10, normal = 25 }

-- The cap now, from the cap here and a lower one dist metres ahead: what still lets the driver brake down to it in
-- time. -> m/s
-- accel: the braking (m/s^2) the road's grip gives at most (nil: the style's own).
function S.brakeCap(style, capHere, capAhead, dist, accel)
  if not capAhead or not capHere or capAhead >= capHere then return capHere end
  local a = math.min(S.BRAKE[style] or 2, accel or math.huge)
  local d = math.max(0, dist + (S.LATE_M[style] or 0))
  return math.min(capHere, math.sqrt(capAhead * capAhead + 2 * a * d))
end

-- How far ahead to look (m) at speed v (m/s): the braking distance down from v plus a margin.
function S.lookDist(v, accel)
  v = math.max(tonumber(v) or 0, 14)
  return math.min(600, v * v / (2 * math.min(1.6, accel or 1.6)) + 60)
end

-- The label over a car: "calm 60 / 60", "normal 72 / 60", "reckless -- / 60" (caps in km/h).
function S.label(d, cap, limit, speed)
  local function k(x) return x and string.format('%.0f', x * S.KMH) or '--' end
  return string.format('%s%s  %s / %s  (%s km/h)', d.style, d.keepLeft and ' (left)' or '', k(cap), k(limit), k(speed))
end

-- The game's traffic pool draws simple_traffic's robot delivery vans ("Careful-Bot", "robotvan_*": a 45 km/h city
-- delivery robot) onto motorways too (owner 2026-12-07: "take these off the highways"). A traffic car whose
-- configuration matches one of these, on a road limited to NO_FAST_ROAD_KMH or more, is swapped for the configuration
-- of another car in the traffic once nobody sees it (the pool reuses its cars, so once is enough).
S.NO_FAST_ROAD = { 'robotvan' }
S.NO_FAST_ROAD_KMH = 70
S.SWAP_EVERY_S = 2
function S.offFastRoads(cfgKey)
  if type(cfgKey) ~= 'string' then return false end
  local k = cfgKey:lower()
  for _, p in ipairs(S.NO_FAST_ROAD) do if k:find(p, 1, true) then return true end end
  return false
end
-- keys: the configurations of the other traffic cars of the same model; rnd() in [0, 1). -> a key | fallback | nil
function S.swapFor(keys, rnd, fallback)
  local ok = {}
  for _, k in ipairs(keys or {}) do
    if type(k) == 'string' and not S.offFastRoads(k) and not k:find('_parked', 1, true) then ok[#ok + 1] = k end
  end
  if #ok == 0 then return fallback end
  return ok[math.min(#ok, math.floor((rnd and rnd() or 0) * #ok) + 1)]
end

return S
