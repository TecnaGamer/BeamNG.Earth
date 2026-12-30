-- Winter grip (winter W1, the server's BNE_WINTER; ~/bnge-tests/winterplan/PLAN.md section 4): the server's snow kernel
-- (server/snow.py, native snow.rs) sends a 'snowstate' per UTC hour / place; here its road and ground conditions become
-- live ground-model values. Loaded by core.lua when the first snowstate arrives, or by wetlook.lua
-- when the weather shown wets the road (setShown: the user, 2026-11-26, "grip should follow the weather shown in game",
-- yes): with neither, nothing here runs, and no ground model is touched.
--
-- Ground models are retuned by NAME (W0 probes P1/P5: be:setGroundModel reaches built terrain and mesh collision, no
-- reloadCollision, ~1 us a call). Several names share a collision id, and aliases share one cdata in
-- core_environment.groundModels while the engine keeps a copy per name: so each target name gets a ground_model() of
-- its own (a copy of its stock values with the condition's), the stock cdata is never written, and a restore hands the
-- stock cdata back. A level load reloads every ground model from the files (environment.lua reloadGroundModels): the
-- once-a-second check sees the new table and applies again.
--   ROAD   terrain carriageways: the layer bngEarthGroundAsphalt's ASPHALT_OLD (+ its alias), terrain cobbles
--   DECK   meshes: bridge decks (bne_bridge_asphalt) and the other asphalt meshes, ASPHALT and two of its aliases
--          (not 'concrete' / 'concrete2', aliases of ASPHALT: tunnel floors keep their grip)
--   OPEN   the open ground's terrain layers (grass, dirt, sand, mud, the snow layer, gravel, rock)
-- The terrain takes one ground model per layer, and every terrain road is one layer (W3 adds a layer per plow class),
-- so ROAD follows the plow class of the road under the player's car (navgraph: drivability and posted speed), with a
-- dwell; DECK follows the same class's bridge row (decks freeze first).
-- Depth (defaultDepth, deep snow) only where it holds: a heightfield keeps a car above 0.20 m of it, a mesh drops the
-- car through it beyond ~0.15 m (probe P6 on Windows): models any mesh uses stay at MESH_DEPTH_MAX.
local M = {}
local i18n = require('beamngEarth/i18n')
local city = require('beamngEarth/wintercity')

M.INTERVAL_S = 1.0          -- the check (class, reload, apply): once a second
M.CLASS_DWELL_S = 2.0       -- a new road class holds this long before the slots follow it (a road crossed does not)
M.STALE_S = 60.0            -- after a new server hello, no snowstate this long: back to stock grip
M.MESH_DEPTH_MAX = 0.12     -- m (0.15 held, 0.20 fell through on a mesh: P6)
M.TERRAIN_DEPTH_MAX = 0.20  -- m (held on terrain: P6)

M.ROAD = { 'ASPHALT_OLD', 'GROUNDMODEL_ASPHALT_OLD', 'COBBLESTONE' }
M.DECK = { 'ASPHALT', 'GROUNDMODEL_ASPHALT1', 'GRID' }
M.OPEN = { 'GRASS', 'DIRT', 'DIRT_DUSTY', 'DIRT_DUSTY_LOOSE', 'SAND', 'MUD', 'SNOW', 'GRAVEL', 'ROCK' }
-- open-ground models only the terrain uses (our materials: art/terrains/main.materials.json; none of the level's mesh
-- materials names them): deeper snow allowed
M.TERRAIN_ONLY = { DIRT_DUSTY = true, DIRT_DUSTY_LOOSE = true, SAND = true, MUD = true, SNOW = true }

-- Road condition slots (the plan's 4.1 starting values [R2], calibrated by stop distances: see CALIBRATION below):
-- static / sliding friction, roughness, stribeck velocity, hydrodynamic friction, the stock collision type (particles,
-- tyre sounds), and whether its depth counts (loose snow, slush).
M.SLOTS = {
  dry        = nil,                                                         -- stock values
  damp       = { 0.90, 0.63, 0.1, 4.5, 0.0006, 'ASPHALT_WET' },
  wet        = { 0.80, 0.55, 0.2, 5.0, 0.0012, 'ASPHALT_WET' },
  salt_wet   = { 0.72, 0.50, 0.2, 5.0, 0.0012, 'ASPHALT_WET' },
  frost      = { 0.35, 0.28, 0.1, 1.5, 0, 'ICE' },
  black_ice  = { 0.21, 0.175, 0.1, 1.0, 0, 'ICE' },         -- (VTI: 0.15-0.30; more in hard frost: M.COLD_GAIN)
  ice        = { 0.14, 0.11, 0.1, 1.0, 0, 'ICE' },          -- (by temperature: M.iceFriction)
  wet_ice    = { 0.13, 0.10, 0.2, 2.0, 0, 'ICE' },          -- (GitHub #1668: 0.07/0.05 stalled cars on gentle hills)
  slush      = { 0.40, 0.33, 0.6, 2.5, 0.002, 'SNOW', true },
  dusting    = { 0.42, 0.40, 0.4, 2.5, 0, 'SNOW' },
  loose      = { 0.38, 0.33, 0.6, 2.5, 0, 'SNOW', true },
  packed     = { 0.31, 0.27, 0.55, 2.0, 0, 'SNOW' },
  packed_icy = { 0.21, 0.175, 0.3, 1.0, 0, 'ICE' },
}
-- Packed snow and the icy slots (and M.ICE_* below) by measured stops (Lu 1994 and 1995, Fairbanks, cars with ABS from
-- 25 mph; Tables 5, 11 and 15 of Scheibe 2002, WSDOT WA-RD 551.1; mean friction = v^2 / 2gd, a slot gives ~0.9 of its
-- static value):
--                 studless winter tyres   studded        all-season
--   packed snow   0.31-0.38               0.27-0.33      0.23-0.33    no gain in the cold: one value
--   ice, 0 degC   0.18                    0.20           0.16
--   ice, -18 degC and under  0.26         0.24-0.25      0.19
M.GRIT = { 0.25, 0.22 }      -- gritted ice / packed ice: at least this (Nordic minor roads)
M.GRIT_COND = { ice = true, black_ice = true, wet_ice = true, frost = true, packed_icy = true, packed = true }
M.TRACK_BONUS = { wet_ice = { 0.04, 0.03 }, ice = { 0.02, 0.02 }, packed_icy = { 0.02, 0.02 } }
M.ICE_WARM, M.ICE_COLD = { -1, 0.17 }, { -15, 0.27 }    -- ice by pavement temperature: most slippery near 0 degC
M.COLD_GAIN = { black_ice = 1.4, packed_icy = 1.25 }    -- the other ice: x this at ICE_COLD's temperature, 1 at ICE_WARM's
-- CALIBRATION (2026-11-24, PC, stock pickup, its own tyres (all-season class), full ABS stops, the run's distance
-- scaled to the exact speed; ~/bnge-tests/winter/w1/calib_runs.jsonl). Terrain carriageway (ASPHALT_OLD), W Colter St,
-- Glendale AZ, flat; median of 3 (2 for the rest), m (ft):
--   condition    30 mph          50 mph         cited target at 31 mph (PLAN.md 4.5 [R2])
--   dry          11.2 (37)       33.0 (108)     10-12 m
--   wet          13.6 (45)       39.2 (129)     13-15 m
--   packed       36.6 (120)      97.7 (321)     36-40 m all-season (27-32 winter tyres); 0.30 gave 32.5 m: now 0.27
--   ice (-5 C)   82.4 (270)      213 (700)      65-80 m winter tyres; all-season ~80-100 m
--   wet_ice      148 (486)                      120-165 m
--   salt_wet 14.9, frost 29.4, slush 25.1, loose 26.2 (3 cm: drag), packed_icy 64.1, black_ice 72.4 (30 mph)
-- Bridge deck (ASPHALT mesh, Mill Ave Tempe, from the crest down a ~6 % grade both ways): dry 11.4, wet 14.6, packed
-- 44.7, ice ~250 m; corrected for the grade (mu = v^2 / 2gd + grade) within ~15 % of the terrain's. Wheel contact ids
-- followed the slot on both (ASPHALT 10, ASPHALT_WET 11, SNOW 22, ICE 21).
-- (All runs here had packed snow at 0.27, ice at 0.14-0.22, black ice at 0.15-0.18 and icy packed snow at 0.17.)
-- AI soak (8 traffic cars, 6 min each, W Camelback Rd, the player parked off the road; crash = a car's damage up by
-- 1000+): dry 0 crashes, median 39 mph; ice without the AI margins 13 crashes, 15.5 mph; with them (AI_MARGIN 0.75)
-- 4, 3.6 mph; (1.0) 5, 9.2 mph; packed snow without 16, 19.1 mph; with (0.75) 7, 16.6 mph.
-- With the planning-horizon patch (module swap, 8 of 8 cars): ice 2 and 0 crashes (9.4 / 6.5 mph), packed snow 3
-- (22.2 mph). The fallback cap alone (every car unpatched): ice 0 and 0 (6.6 / 6.9 mph), packed snow 9 (20.8 mph).
-- Grip pass 2 (2026-11-27, broker jobs on Windows and the Deck, stock pickup d15_4wd_A, W Camelback Rd westbound,
-- full ABS stops, the wheels spun up before the slot is set; ~/bnge-tests/codexgriptune2/gamereq): steady
-- deceleration, 30 / 60 mph distances scaled to the exact speed: dry 0.93-0.95 g, 35 / 132 ft; damp 0.82-0.85, 38 /
-- 144; wet 0.70-0.73, 43 / 166 (no loss with speed: none in the slot, only the aquaplaning film); salt_wet 0.63-0.65,
-- 49 / 184; dusting 0.38-0.39, 79 / 304; slush 0.32, 96 / 366; loose 0.28-0.31, 106 / 382; frost 0.29-0.30, 102 /
-- 388. Steady circle (fixed steer, coasting, every ground name at the slot): ASPHALT_OLD 0.78 g, wet 0.66, slush
-- 0.32, frost 0.32, loose 0.30, packed 0.22-0.23, black ice 0.14, ice (-5) 0.11, wet ice 0.05.
-- Below ~0.3 the stock ABS in its default 'realistic' mode collapses: its speed estimate (wheels.lua
-- updateVirtualAirspeed) is pulled toward the wheel speed after 0.3 s over 30 % slip, which a wheel spinning back up
-- on snow or ice cannot avoid, so the wheels lock and the truck spins (packed snow 30 mph: 0.07-0.17 g, yaw 23-180
-- deg, 6 of 7 runs). With 'arcade' ABS (the true speed) packed snow stops straight in 123 ft (0.22 g, the slot's
-- figure, as the W1 runs above); icier slots still yaw 28-110 deg with either.
-- Pass 2b (the user: "Patch the ABS"): vehicle extension beamngEarth_absFix (syncVehicles below), at the default
-- 'realistic' ABS: packed snow 30 mph 134-137 ft straight (0.225 g; without the fix 284 ft and a 94 deg spin), 60 mph
-- 515 ft straight; with its ice slip target (0.03 + 0.8 / speed) black ice (now 0.18 / 0.14) 248 ft, yaw 3-8 deg;
-- ice -5 degC 312-317 ft (0.09 g), yaw 15-58 deg (was 65-180 and 600+ ft); ice -15 degC 187-191 ft straight; ice -1 degC
-- 452-549 ft, yaw 60-70; wet ice 554 ft straight / 1084 ft spun; packed icy 250-261 ft. A softer Stribeck (2-3 m/s)
-- on the icy slots did not steady them: kept at 1. Wet with the speed loss (aquaplane setWet): 30 mph 44 ft, 60 mph
-- 192 ft (0.67 g; 166 ft before). Steady circle: wet 0.67 g, packed 0.23, ice 0.11, black ice 0.18, wet ice 0.07.
-- Pass 2c: the pickup's remaining yaw on ice is its locked 4WD (transfer case 'locked', its only mode), not the road
-- (the same on Bonneville's flat salt) nor the slots: the FWD Covet stops straight (yaw within 5 deg) on ice -5 degC
-- (268-274 ft, 0.11 g), -1 degC (397 ft, 0.07 g), wet ice (481 ft, 0.06 g), black ice (185 ft, 0.16 g), packed snow
-- (128 ft, 0.24 g; its stock ABS copes there even without the fix).
-- Open ground by depth bin D1..D6 (static, sliding, roughness): thin cover over grass to deep snow
M.GROUND = { { 0.55, 0.45, 0.4 }, { 0.45, 0.38, 0.6 }, { 0.40, 0.35, 0.65 }, { 0.38, 0.33, 0.7 }, { 0.36, 0.32, 0.7 },
  { 0.35, 0.31, 0.7 } }
M.FLUID = { density = 300, k = 800, n = 0.45, shear = 3000 }   -- the snow layer's resistance (P6 used 400 / 1200 / 7000)
-- The AI's speed in our speed cap (speeding.lua) per condition (plan 4.4: ~0.8 packed snow, 0.65 ice)
M.SPEED = { dry = 1, damp = 1, wet = 0.95, salt_wet = 0.92, frost = 0.8, black_ice = 0.65, ice = 0.65, wet_ice = 0.6,
  slush = 0.75, dusting = 0.85, loose = 0.75, packed = 0.8, packed_icy = 0.7 }
M.LABEL = { dry = 'Dry road', damp = 'Damp road', wet = 'Wet road', salt_wet = 'Wet, salted', frost = 'Frost',
  black_ice = 'Black ice', ice = 'Ice', wet_ice = 'Wet ice', slush = 'Slush', dusting = 'Dusting of snow',
  loose = 'Loose snow', packed = 'Packed snow', packed_icy = 'Icy packed snow' }

local ROAD_LABEL_KEYS = {
  dry = 'hud.roadCondition.dry',
  damp = 'hud.roadCondition.damp',
  wet = 'hud.roadCondition.wet',
  salt_wet = 'hud.roadCondition.saltWet',
  frost = 'hud.roadCondition.frost',
  black_ice = 'hud.roadCondition.blackIce',
  ice = 'hud.roadCondition.ice',
  wet_ice = 'hud.roadCondition.wetIce',
  slush = 'hud.roadCondition.slush',
  dusting = 'hud.roadCondition.dusting',
  loose = 'hud.roadCondition.loose',
  packed = 'hud.roadCondition.packed',
  packed_icy = 'hud.roadCondition.packedIcy',
}

local state = nil            -- the last snowstate
local shown = nil            -- the weather shown's road condition (wetlook.lua setShown): 'damp' / 'wet' or nil
local forced = nil           -- M.force's condition (calibration / the presets on the mod side), nil: the state's
local applied = {}           -- name -> signature of the values set ('stock' after a restore)
local keep = {}              -- name -> the ground_model() handed to the engine (kept alive)
local gmTable, gmProbe = nil, nil
local timer, clock = 0, 0
local cls, clsCand, clsSince = 2, nil, 0
local pendingSince = nil
local readoutText, readoutRevision = '', -1
M.calls, M.applies = 0, 0

-- Pure: the plow class 0..4 of a road from navgraph's edge (drivability, posted speed m/s): motorways and trunks P0,
-- the other full-drivability roads (primary, secondary) P1, tertiary P2, residential / unclassified / living streets
-- P3, service roads and tracks P4 (server/navgraph.py DRIVE).
function M.classOf(drivability, posted)
  local d = tonumber(drivability)
  if not d then return 2 end
  if d >= 1.0 then return (tonumber(posted) or 0) >= 24.5 and 0 or 1 end
  if d >= 0.85 then return 2 end
  if d >= 0.5 then return 3 end
  return 4
end

-- Pure: how far pavement temperature tc (degC; nil: warm) is from ICE_WARM's (0) to ICE_COLD's (1): meltwater
-- lubricates ice near 0 degC, none does in hard frost.
local function coldShare(tc)
  local w, c = M.ICE_WARM[1], M.ICE_COLD[1]
  return (math.max(c, math.min(w, tonumber(tc) or w)) - w) / (c - w)
end

-- Pure: ice friction (static, sliding) at pavement temperature tc (degC).
function M.iceFriction(tc)
  local s = M.ICE_WARM[2] + (M.ICE_COLD[2] - M.ICE_WARM[2]) * coldShare(tc)
  return s, 0.8 * s
end

-- Pure: the slot values {static, sliding, rough, stribeck, hydro, ctype, depth} of a road row
-- {cond, depthMm, tempC, edgeCond, edgeMm, grit, track}, the depth capped at cap (m); nil = stock.
function M.roadValues(row, cap)
  if type(row) ~= 'table' then return nil end
  local cond = row[1]
  local s = M.SLOTS[cond]
  if not s then return nil end
  local st, sl = s[1], s[2]
  if cond == 'ice' then st, sl = M.iceFriction(row[3]) end
  if M.COLD_GAIN[cond] then
    local k = 1 + (M.COLD_GAIN[cond] - 1) * coldShare(row[3])
    st, sl = st * k, sl * k
  end
  local tb = M.TRACK_BONUS[cond]
  if tb then
    local tr = math.max(0, math.min(1, tonumber(row[7]) or 0))
    st, sl = st + tb[1] * tr, sl + tb[2] * tr
  end
  if row[6] == 1 and M.GRIT_COND[cond] then
    st, sl = math.max(st, M.GRIT[1]), math.max(sl, M.GRIT[2])
  end
  local depth = s[7] and math.min(cap, (tonumber(row[2]) or 0) / 1000) or 0
  return { st, sl, s[3], s[4], s[5], s[6], depth }
end

-- Pure: the open ground's values from the snowstate ground [depthMm, bin, cover, wet, crust, swe, age]; nil = stock.
-- Sinkage, not depth (plan 4.2): fresh snow lets a wheel down ~80 % of it, a crust halves that.
function M.groundValues(g, cap)
  if type(g) ~= 'table' then return nil end
  local bin = tonumber(g[2]) or 0
  if bin < 1 then return nil end
  local v = M.GROUND[math.min(bin, #M.GROUND)]
  local depth = 0
  if bin >= 3 then
    depth = (tonumber(g[1]) or 0) / 1000 * 0.8
    if g[5] == 1 then depth = depth * 0.5 end
    depth = math.min(cap, depth)
  end
  local st, sl = v[1], v[2]
  if g[5] == 1 then st, sl = st * 0.85, sl * 0.85 end    -- (an icy crust)
  return { st, sl, v[3], 2.5, 0, 'SNOW', depth }
end

local function sig(v)
  if not v then return 'stock' end
  return string.format('%.3f/%.3f/%.2f/%.2f/%.4f/%s/%.3f', v[1], v[2], v[3], v[4], v[5], v[6], v[7])
end

local function ctypeId(name)
  local ok, particles = pcall(require, 'particles')
  if not ok or not particles then return nil end
  local ok2, id = pcall(function()
    return particles.getOrAddMaterialIDByName(particles.getMaterialsParticlesTable(), name)
  end)
  return ok2 and id or nil
end

-- Set one name's values (v nil: its stock cdata back). Returns true when the engine was called.
local function setModel(gms, name, v)
  local h = gms[name]
  if not h or not h.cdata then return false end
  local s = sig(v)
  if applied[name] == s then return false end
  if not v and applied[name] == nil then return false end    -- (never set by us: its stock values stand)
  local ok = pcall(function()
    if not v then
      be:setGroundModel(name, h.cdata)
      keep[name] = nil
    else
      local src, gm = h.cdata, ground_model()
      for _, f in ipairs({ 'hydrodynamicFriction', 'strength', 'fluidDensity', 'flowConsistencyIndex',
          'flowBehaviorIndex', 'dragAnisotropy', 'skidMarks', 'shearStrength', 'collisiontype' }) do
        gm[f] = src[f]
      end
      gm.staticFrictionCoefficient, gm.slidingFrictionCoefficient = v[1], v[2]
      gm.roughnessCoefficient, gm.stribeckVelocity, gm.hydrodynamicFriction = v[3], v[4], v[5]
      local id = ctypeId(v[6])
      if id then gm.collisiontype = id end
      gm.defaultDepth = v[7] or 0
      if (v[7] or 0) > 0 then
        gm.fluidDensity, gm.flowConsistencyIndex = M.FLUID.density, M.FLUID.k
        gm.flowBehaviorIndex, gm.shearStrength = M.FLUID.n, M.FLUID.shear
      end
      gm.skidMarks = false
      be:setGroundModel(name, gm)
      keep[name] = gm
    end
  end)
  M.calls = M.calls + 1
  if ok then applied[name] = s end
  return ok
end

local function envModels()
  local env = rawget(_G, 'core_environment')
  return env and env.groundModels or nil
end

-- The weather shown (wetlook.lua: its own model of the rain the weather shows; the setting 'Wet road grip') and the real
-- road (the snowstate): the wetter of the two, so a preset storm over a dry real road is wet, and a real wet road
-- under a clear sky stays wet. Snow and ice (anything not a wet condition) keep priority over a shown wet.
M.WET_RANK = { dry = 0, damp = 1, wet = 2, salt_wet = 3 }

-- Pure: road row (or nil: no snowstate) with the shown condition (nil, 'damp' or 'wet') taken where it is wetter; a
-- new row when there is none (no temperature: the readout names no degrees).
function M.mergeShown(row, cond)
  local rk = cond and M.WET_RANK[cond]
  if not rk or rk == 0 then return row end
  if type(row) ~= 'table' then return { cond, 0, nil, cond, 0, 0, 1 } end
  local have = M.WET_RANK[row[1]]
  if not have or have >= rk then return row end
  local out = {}
  for i = 1, 7 do out[i] = row[i] end
  out[1] = cond
  local edge = M.WET_RANK[row[4]]
  if edge and edge < rk then out[4] = cond end
  return out
end

-- Pure: the row of plow class c (0..4) among rows P0..P4 (a snowstate's roads or bridges) that the slots and the wet
-- look follow. Snow, slush, frost and ice stay the class's own (plowing and salting differ by class, and W3 draws them
-- per class). A wet-film condition (dry / damp / wet / salt_wet, WET_RANK) is the wettest wet-film row of any class,
-- the same on every class: the terrain's carriageways are ONE layer and the wet look is the whole scene's, so taking
-- the class under the car flipped the entire road between wet and dry at each turn onto another kind of street
-- (Baltimore, 2026-11-28: P0-P2 dry, P3-P4 wet an hour after rain; snow.rs dries busier roads faster).
function M.stableRow(list, c)
  if type(list) ~= 'table' then return nil end
  local own = list[(tonumber(c) or 2) + 1]
  if type(own) ~= 'table' or not M.WET_RANK[own[1]] then return own end
  local best = own                -- (its own row while none is wetter: its own pavement temperature)
  for i = 1, 5 do
    local r = list[i]
    local rk = type(r) == 'table' and M.WET_RANK[r[1]]
    if rk and rk > M.WET_RANK[best[1]] then best = r end
  end
  return best
end

-- Pure: road row with its wet-film conditions (damp / wet / salt_wet, WET_RANK) dry; snow, slush, frost and ice kept
-- (tq279, Codex P2): the server's rain history while the Weather page's Wet roads is off or another weather is shown.
function M.dryFilm(row)
  if type(row) ~= 'table' then return row end
  local a, b = M.WET_RANK[row[1]], M.WET_RANK[row[4]]
  if not ((a and a > 0) or (b and b > 0)) then return row end
  local out = {}
  for i = 1, 7 do out[i] = row[i] end
  if a then out[1] = 'dry' end
  if b then out[4] = 'dry' end
  return out
end

-- Does the server's rain film reach the grip? weather.lua serverWetGrip: Wet roads on and the real weather shown (no
-- weather extension: as before).
function M.serverWet()
  local w = rawget(_G, 'beamngEarth_weather') or package.loaded['beamngEarth/weather']
  if type(w) ~= 'table' or type(w.serverWetGrip) ~= 'function' then return true end
  return w.serverWetGrip() and true or false
end

-- The road row the slots follow now: { road row, bridge row } of the class under the car, or the forced condition's.
local function rows()
  if forced then
    local r = { forced, 30, -5, forced, 30, 0, 0 }
    return r, r
  end
  local road, deck = nil, nil
  if state and type(state.roads) == 'table' then
    road = M.stableRow(state.roads, cls)
    deck = type(state.bridges) == 'table' and M.stableRow(state.bridges, cls) or nil
    if not M.serverWet() then road, deck = M.dryFilm(road), M.dryFilm(deck) end
    if city.city then road, deck = city.treat(road), city.treat(deck) end
  end
  if shown then
    road = M.mergeShown(road, shown)
    deck = deck and M.mergeShown(deck, shown) or nil
  end
  return road, deck
end

-- Apply the current targets to every name (only the changed ones reach the engine).
function M.apply()
  local gms = envModels()
  if not gms then return 0 end
  if gmTable == nil then gmTable, gmProbe = gms, gms.ASPHALT_OLD and gms.ASPHALT_OLD.cdata or nil end
  local road, deck = rows()
  local n = 0
  local rv = M.roadValues(road, M.TERRAIN_DEPTH_MAX)
  local mv = M.roadValues(road, M.MESH_DEPTH_MAX)
  for _, name in ipairs(M.ROAD) do
    -- (the terrain road layer is terrain only; COBBLESTONE likewise: terrain cobbles. ASPHALT_OLD can also sit on
    -- stock meshes (the gridmap floor, W0 Windows probe): mesh cap there)
    if setModel(gms, name, name == 'COBBLESTONE' and rv or mv) then n = n + 1 end
  end
  local dv = M.roadValues(deck or road, M.MESH_DEPTH_MAX)
  for _, name in ipairs(M.DECK) do
    if setModel(gms, name, dv) then n = n + 1 end
  end
  local g = (not forced) and state and state.ground or nil
  for _, name in ipairs(M.OPEN) do
    local cap = M.TERRAIN_ONLY[name] and M.TERRAIN_DEPTH_MAX or M.MESH_DEPTH_MAX
    if setModel(gms, name, M.groundValues(g, cap)) then n = n + 1 end
  end
  if n > 0 then M.applies = M.applies + 1 end
  return n
end

-- Every touched name back to its stock values.
function M.restore()
  local gms = envModels()
  if gms then
    for name, s in pairs(applied) do
      if s ~= 'stock' then setModel(gms, name, nil) end
    end
  end
  applied, keep = {}, {}
end

local function tempText(c)
  local stg = rawget(_G, 'settings')
  local ok, unit = pcall(function() return stg and stg.getValue and stg.getValue('uiUnitTemperature') end)
  if ok and (unit == 'f' or unit == 'F') then return string.format('%d\194\176F', math.floor(c * 9 / 5 + 32.5)) end
  return string.format('%d\194\176C', math.floor(c + 0.5))
end

local function roadLabel(condition, fallback)
  local key = ROAD_LABEL_KEYS[condition]
  return key and i18n.critical(key, nil, fallback) or fallback
end

-- Pure-ish: the readout for the status bar ("Packed snow, -6 degC  bridges: ice"), '' on a dry road with no snow.
function M.composeReadout(road, deck, ground)
  if type(road) ~= 'table' then return '' end
  local cond = road[1]
  local snowy = type(ground) == 'table' and (tonumber(ground[2]) or 0) >= 1
  local deckBad = type(deck) == 'table' and deck[1] ~= cond and (M.SPEED[deck[1]] or 1) < (M.SPEED[cond] or 1)
  if cond == 'dry' and not snowy and not deckBad then return '' end
  local tc = tonumber(road[3])
  local s = roadLabel(cond, M.LABEL[cond] or cond) .. (tc and ', ' .. tempText(tc) or '')
  if deckBad then
    local fallback = string.lower(M.LABEL[deck[1]] or deck[1])
    s = s .. ', ' .. i18n.critical('hud.roadCondition.bridges',
      { condition = roadLabel(deck[1], fallback) }, 'bridges: ' .. fallback)
  end
  return s
end

function M.readout()
  if readoutRevision ~= i18n.revision then
    local road, deck = rows()
    readoutText = M.composeReadout(road, deck, state and state.ground)
    readoutRevision = i18n.revision
  end
  return readoutText
end

-- The AI's speed factor (speeding.lua) for the road under the player.
function M.speedFactor()
  local road = rows()
  return type(road) == 'table' and M.SPEED[road[1]] or 1
end

-- The AI's winter margins (plan 4.4). The stock AI plans its braking and cornering from obj:getStaticFrictionCoef()
-- (ai.lua: ego.staticFrictionCoef = staticFrictionCoefMult * that), which does NOT follow a live ground-model change
-- (W0 probe P1: 0.70 before and after a cut): on our ice it planned as on dry asphalt, and crashed (the soak). So its
-- multiplier carries the slot's grip against the stock road's (0.95 x static / 0.96, the margin of PLAN 4.4 on top),
-- its look-ahead grows with the stopping distance (0.6 x 1/sqrt(grip), at most 1.8), and traffic's base aggression
-- drops to 0.25 on any slippery road. Pure: {staticFrictionCoefMult, lookAheadKv} or nil (stock).
M.AI_STOCK_STATIC = 0.96     -- ASPHALT_OLD's static friction (the dry reference)
M.AI_MARGIN = 1.0            -- the share of the grip the AI is told it has (plan 4.4 said 0.75: on ice that left
                             -- traffic at a 3.6 mph median, 1.0 at 9.2 mph with the same crashes, 4 vs 5 in 6 min)
M.AI_AGGRESSION = 0.25       -- traffic base aggression on a slippery road (stock 0.35)
M.AI_MARGINS = true          -- (false: the AI left as stock: the soak's comparison)
-- The planning-horizon patch and its fallback cap (below) only below this share of the dry grip: the stock plan floor
-- assumes 0.2 g of braking, which a wet road (0.83) or a salted wet one (0.75) gives four times over; snow, slush,
-- frost and ice do not. A wet road (common now: it follows the weather shown) gets the margins alone.
M.AI_PATCH_GRIP = 0.5
function M.aiParamsFor(road)
  if not M.AI_MARGINS then return nil end
  local v = M.roadValues(road, 0)
  if not v then return nil end
  local grip = math.min(1, v[1] / M.AI_STOCK_STATIC)
  if grip >= 0.9 then return nil end
  return { staticFrictionCoefMult = 0.95 * grip * M.AI_MARGIN,
    lookAheadKv = math.min(1.8, 0.6 / math.sqrt(math.max(grip, 0.01))), patch = grip < M.AI_PATCH_GRIP }
end
function M.aiParams() return M.aiParamsFor((rows())) end

-- The AI's planning horizon on low grip (vehicle extension beamngEarth_winterAi): stock ai.lua's getMinPlanLen floors
-- the braking it plans for at 0.2 g, so on ice it looked ~60 % as far ahead as it needed to stop. While the road is
-- slippery each AI car gets that one function with a 0.05 floor, after this exact stock text was found in the game's
-- ai.lua (a game update that changed it: no patch). A car whose patch is not confirmed (the text changed, no debug
-- library in its Lua, not reported yet) gets the fallback: its speed capped where its 20 m minimum plan covers its stop,
-- sqrt(2 g mult 20 m) (~15 mph on ice, ~23 mph on packed snow; speeding.lua). Winter never runs without one of the two.
-- tools/compat_check.py checks the text after a game update.
M.AI_FLOOR = 0.05
M.AI_PLAN_MIN_M = 20
M.AI_STOCK_FN = table.concat({
  'local function getMinPlanLen(limLow, speed, accelg)',
  '  -- given current speed, distance required to come to a stop if I can decelerate at 0.2g',
  '  limLow = limLow or 150',
  '  speed = speed or ego.speed',
  '  accelg = max(0.2, accelg or 0.2)',
  '  return min(550, max(limLow, 0.5 * speed * speed / (accelg * g)))',
  'end' }, '\n')

-- Pure: the line the stock getMinPlanLen starts on in ai.lua's text, or nil when that exact function is not there.
function M.aiPatchLine(text)
  if type(text) ~= 'string' then return nil end
  text = text:gsub('\r\n', '\n')
  local i = text:find(M.AI_STOCK_FN, 1, true)
  if not i then return nil end
  local _, n = text:sub(1, i):gsub('\n', '')
  return n + 1
end

local aiLine, aiChecked, aiWarned = nil, false, false
local aiPatched = {}             -- vehicle id -> true (confirmed) / false (failed)
local function warnOnce(msg)
  if aiWarned then return end
  aiWarned = true
  if log then log('W', 'beamngEarth.winter', msg) end
end
function M.aiLine()
  if not aiChecked then
    aiChecked = true
    local rf = rawget(_G, 'readFile')
    local ok, text = pcall(function() return rf and rf('/lua/vehicle/ai.lua') end)
    aiLine = M.aiPatchLine(ok and text or nil)
    if not aiLine then
      warnOnce('ai.lua getMinPlanLen not the known stock text (a game update?): AI traffic speed capped on snow and ice '
        .. 'instead of the planning-horizon patch')
    end
  end
  return aiLine
end
function M._setAiText(text) aiChecked, aiLine = true, M.aiPatchLine(text) end     -- (tests)

-- The vehicle command that patches (line given) or unpatches its AI, or nil when the patch is unavailable.
function M.aiPatchCommand(on)
  local line = on and M.aiLine() or nil
  if on and not line then return nil end
  return string.format("if not beamngEarth_winterAi then extensions.load('beamngEarth_winterAi') end "
    .. "if beamngEarth_winterAi then beamngEarth_winterAi.apply(%s, %.3f) end", line and tostring(line) or 'nil',
    M.AI_FLOOR)
end

-- winterAi's answer (vehicle Lua -> game engine). A swapped module (either way) starts without the car's AI setup: the
-- traffic system sets its mode, aggression and speed mode again, and speeding.lua sends its cap and margins again.
function M.aiPatchResult(id, ok, wanted)
  local was = aiPatched[id]
  if wanted then
    aiPatched[id] = ok == true
    if not ok then warnOnce('a vehicle AI could not take the planning-horizon patch: its speed is capped on snow and ice') end
  else
    aiPatched[id] = nil
  end
  -- (only on a change: a repeated command finds the module already swapped and answers again)
  if (ok and was ~= true) or (not wanted and was == true) then
    local gt = rawget(_G, 'gameplay_traffic')
    local veh = gt and gt.getTrafficData and (gt.getTrafficData() or {})[id]
    if veh and veh.setAiMode then pcall(veh.setAiMode, veh) end
    local sp = package.loaded['beamngEarth/speeding']
    if sp and sp.forget then sp.forget(id) end
  end
end
function M.aiPatchedCar(id) return aiPatched[id] end

-- The fallback speed cap (m/s) for AI car id on the current road, or nil (no slippery road, or its patch confirmed).
function M.aiSpeedCap(id)
  local p = M.aiParams()
  if not p or not p.patch or aiPatched[id] == true then return nil end
  return math.sqrt(2 * 9.81 * p.staticFrictionCoefMult * M.AI_PLAN_MIN_M)
end

-- Every vehicle's grip helpers (vehicle extensions, the user 2026-11-27): the ABS fix on snow and ice
-- (beamngEarth_absFix: the stock 'realistic' ABS's speed estimate collapses on grip under ~0.3, see the calibration
-- notes) and the wet speed loss on wet roads (beamngEarth_aquaplane setWet). Each vehicle gets the command at a change
-- of the two flags, and again every VEH_RESEND_S (a reloaded or new car); with both off and nothing sent nothing runs.
-- The vehicle side acts per tyre, by its contact (snow / ice, wet asphalt), so a dry tunnel floor or a gritted road
-- under a snowy sky keeps the stock behaviour. Each machine's own cars only (BeamMP: MPVehicleGE.isOwn).
M.ABS_FIX = true
M.WET_SPEED = true
M.VEH_RESEND_S = 10
M.LOW_GRIP_TYPES = { SNOW = true, ICE = true }

-- Pure: the flags { absFix, wet } for the road and deck rows and the open ground (snowstate ground row).
function M.vehicleFlags(road, deck, ground)
  local abs, wet = false, false
  for _, r in ipairs({ road or false, deck or false }) do
    local v = r and M.roadValues(r, 0)
    if v then
      if M.LOW_GRIP_TYPES[v[6]] then abs = true end
      if M.WET_RANK[r[1]] and M.WET_RANK[r[1]] > 0 then wet = true end
    end
  end
  if M.groundValues(ground, 0) then abs = true end        -- (snow on the open ground: its slot is 'SNOW')
  return M.ABS_FIX and abs or false, M.WET_SPEED and wet or false
end

-- Pure: the vehicle command for the flags.
function M.vehicleCommand(abs, wet)
  return string.format("if %s or beamngEarth_absFix then extensions.load('beamngEarth_absFix') end "
    .. "if beamngEarth_absFix then beamngEarth_absFix.set(%s) end "
    .. "if %s or beamngEarth_aquaplane then extensions.load('beamngEarth_aquaplane') end "
    .. "if beamngEarth_aquaplane and beamngEarth_aquaplane.setWet then beamngEarth_aquaplane.setWet(%s) end",
    tostring(abs), tostring(abs), tostring(wet), tostring(wet))
end

local vehSent = {}            -- vehicle id -> { command, at }
local function ownVehicle(id)
  local mp = rawget(_G, 'MPVehicleGE')
  if type(mp) == 'table' and type(mp.isOwn) == 'function' then
    local ok, v = pcall(mp.isOwn, id)
    return ok and v == true
  end
  return true
end

-- Send the flags to every own vehicle where they changed (or VEH_RESEND_S passed). Returns the count sent.
function M.syncVehicles(now, off)
  local abs, wet = false, false
  if not off then
    local road, deck = rows()
    abs, wet = M.vehicleFlags(road, deck, (not forced) and state and state.ground or nil)
  end
  if not abs and not wet and next(vehSent) == nil then return 0 end
  local cmd = M.vehicleCommand(abs, wet)
  local seen, n = {}, 0
  local all = rawget(_G, 'getAllVehicles')
  for _, veh in ipairs(type(all) == 'function' and (all() or {}) or {}) do
    local ok, id = pcall(veh.getID, veh)
    if ok and id and ownVehicle(id) then
      seen[id] = true
      local s = vehSent[id]
      if not s or s[1] ~= cmd or (now or 0) - s[2] >= M.VEH_RESEND_S then
        pcall(veh.queueLuaCommand, veh, cmd)
        vehSent[id] = { cmd, now or 0 }
        n = n + 1
      end
    end
  end
  for id in pairs(vehSent) do if not seen[id] then vehSent[id] = nil end end
  if not abs and not wet then vehSent = {} end       -- (all told: idle from here)
  M.vehSends = (M.vehSends or 0) + n
  return n
end

local function refreshReadout()
  local road, deck = rows()
  readoutText = M.composeReadout(road, deck, state and state.ground)
  readoutRevision = i18n.revision
  if (state or forced or shown) and M._aggression then M._aggression(M.AI_MARGINS and M.speedFactor() < 0.9) end
  M.syncVehicles(clock)
end

-- The other modules' hooks (only once winter runs): the AI's speed factor, the status bar's readout.
local savedAggression = nil
-- traffic's base aggression: AI_AGGRESSION while the road is slippery, its own value back after
local function aggression(slippery)
  local gt = rawget(_G, 'gameplay_traffic')
  if not (gt and gt.getTrafficVars and gt.setTrafficVars) then return end
  if slippery and savedAggression == nil then
    local ok, vars = pcall(gt.getTrafficVars)
    savedAggression = ok and type(vars) == 'table' and vars.baseAggression or 0.35
    pcall(gt.setTrafficVars, { baseAggression = M.AI_AGGRESSION })
  elseif not slippery and savedAggression ~= nil then
    pcall(gt.setTrafficVars, { baseAggression = savedAggression })
    savedAggression = nil
  end
end
M._aggression = aggression    -- (tests)

local function hook(on)
  local sp, sb = package.loaded['beamngEarth/speeding'], package.loaded['beamngEarth/statusbar']
  if sp then sp.winter = on and M or nil end
  if sb then sb.extra = on and M.readout or nil end
  if not on then aggression(false) M.syncVehicles(clock, true) end
end

-- The place the states are for: a number that changes with the first state after a teleport (onTeleport: the
-- server sends the destination's state after the new anchor, snow.py Tracker) and with one from more than PLACE_M
-- away from the last one's site, not with the hourly states of one place (wetlook.lua: a new place's road wetness is
-- shown at once, one place's changes over minutes).
M.PLACE_M = 25000
local place, placeAt, teleported = 0, nil, false
function M.place() return place end

-- core.lua: a teleport starts. The origin's state no longer holds (its wet road, its snow): the grip and the readout
-- go back to stock (or the weather shown's) until the destination's state comes, which is then a new place (Codex on
-- 17fb1d0e: a 5-25 km teleport's dry destination kept the origin's place and dried slowly from its wet road).
function M.onTeleport()
  teleported = true
  city.reset()
  if state == nil then return end
  state = nil                     -- (W3's road materials keep their look until the destination's: winterroad.lua)
  if shown or forced then
    M.apply()                     -- (the weather shown's wet road or the forced condition stays)
    refreshReadout()
    return
  end
  M.restore()
  readoutText = ''
  hook(false)
end

-- Pure: is (lat, lon) more than m from at {lat, lon} (nil: yes)? Equirectangular, enough for tens of km.
function M.farFrom(at, lat, lon, m)
  lat, lon = tonumber(lat), tonumber(lon)
  if not at or not lat or not lon then return true end
  local k = 111320
  local dx = (lon - at[2]) * k * math.cos(math.rad(0.5 * (lat + at[1])))
  local dy = (lat - at[1]) * k
  return dx * dx + dy * dy > m * m
end

-- core.lua: a snowstate from the server.
function M.onState(msg)
  if type(msg) ~= 'table' or type(msg.roads) ~= 'table' then return end
  if teleported or M.farFrom(placeAt, msg.lat, msg.lon, M.PLACE_M) then
    place, teleported = place + 1, false
    placeAt = (tonumber(msg.lat) and tonumber(msg.lon)) and { tonumber(msg.lat), tonumber(msg.lon) } or nil
  end
  state, pendingSince = msg, nil
  hook(true)
  M.apply()
  refreshReadout()
  -- winter W3 (the server's snowroad.py): the road skins' winter materials, loaded with the first look
  if type(msg.look) == 'table' then
    M._road = M._road or require('beamngEarth/winterroad')
    local ok, err = pcall(M._road.onState, msg)
    if not ok and log then log('E', 'beamngEarth.winter', 'winterroad: ' .. tostring(err)) end
  end
end

-- core.lua: a new server hello. Its snowstate follows the first pose; none within STALE_S (a server without winter):
-- stock grip again.
function M.onHello()
  pendingSince = clock
end

-- Calibration and testing (console: require('beamngEarth/winter').force('ice')): every road and deck at one
-- condition, open ground stock; nil: the server's state again.
function M.force(cond)
  forced = (cond ~= nil and M.SLOTS[cond] ~= nil or cond == 'dry') and cond or nil
  if forced then hook(true) end
  M.apply()
  refreshReadout()
  return forced
end

-- wetlook.lua: the weather shown's road condition (nil dry, 'damp', 'wet'), at its changes only (its check every
-- CHECK_S; nil with the weather Off or the setting off). The ground models change here only when that changes.
function M.setShown(cond)
  cond = (cond == 'damp' or cond == 'wet') and cond or nil
  if cond == shown then return false end
  shown = cond
  if shown or state or forced then
    hook(true)
    M.apply()
  else
    hook(false)
    M.restore()             -- (every name back to stock: nothing of ours left, the check idles)
  end
  refreshReadout()
  return true
end
function M.shown() return shown end

local function carPosition()
  local id = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or -1
  local obj = id and id >= 0 and getObjectByID(id) or nil
  return obj and obj:getPosition() or nil
end

local function roadClassAt(p)
  local ng = package.loaded['beamngEarth/navgraph']
  if not (ng and ng.speedProfileAt and p) then return nil end
  local ok, r = pcall(ng.speedProfileAt, p.x, p.y, p.z)
  if not ok or type(r) ~= 'table' or (r.distance or 99) > 12 then return nil end
  return M.classOf(r.drivability, r.posted or r.target)
end

-- core.lua, every frame while loaded: the once-a-second check.
function M.update(dt)
  clock = clock + (dt or 0)
  timer = timer - (dt or 0)
  if timer > 0 then return end
  timer = M.INTERVAL_S
  if pendingSince and clock - pendingSince > M.STALE_S then
    pendingSince, state = nil, nil
    if shown and not forced then
      M.apply()             -- (the weather shown's wet road stays; the snowstate's slots go)
      refreshReadout()
      return
    end
    M.restore()
    readoutText = ''
    if not forced then hook(false) end
    return
  end
  local gms = envModels()
  if gms ~= gmTable or (gms and gms.ASPHALT_OLD and gms.ASPHALT_OLD.cdata) ~= gmProbe then
    -- (a level load reloaded every ground model: our values are gone, the stock ones back)
    gmTable, gmProbe = gms, gms and gms.ASPHALT_OLD and gms.ASPHALT_OLD.cdata or nil
    applied, keep = {}, {}
  end
  if not (state or forced or shown or next(applied) or M._road) then return end   -- (loaded, nothing to do: dry)
  local p = state and carPosition() or nil
  local c = roadClassAt(p)                           -- (the shown weather's row is the same on every class)
  if p then city.update(state, p.x, p.y, clock) end
  if c and c ~= cls then
    if c ~= clsCand then clsCand, clsSince = c, clock end
    if clock - clsSince >= M.CLASS_DWELL_S then cls, clsCand = c, nil end
  elseif c == cls then
    clsCand = nil
  end
  if state or forced or shown then
    M.apply()
    refreshReadout()
  end
  if M._road then pcall(M._road.check) end     -- (winter W3: the road materials' values still ours)
end

function M.reset()
  if M._road then M._road.reset() end
  M.restore()
  hook(false)
  state, forced, shown, pendingSince, readoutText = nil, nil, nil, nil, ''
  gmTable, gmProbe, cls, clsCand = nil, nil, 2, nil
  placeAt = nil
  city.reset()
end

function M._state() return state, cls, applied end     -- (tests)
function M._setClass(c) cls = c end                     -- (tests)

return M
