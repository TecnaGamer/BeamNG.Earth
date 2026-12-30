-- BeamNG.Earth: the wet look of our meshes (the weather plan 4.4 item 6; weather phase B): sidewalks, curbs, markings,
-- mesh roads and bridge decks, buildings and roofs go darker and glossier while the ground is wet (Lagarde's wet
-- surfaces: a porous surface darkens as water fills its pores, every surface's roughness falls as a water film forms;
-- screen-space reflections, where the player has them, then show the lamps and the sky in it).
--
-- How wet: the wetter of winter W1's road surface state when the server sends one (beamngEarth/winter's snowstate: the
-- road class under the car, its condition dry / damp / wet / salt_wet / slush ...; BNE_WET_ROADS: the REAL road) and this
-- module's own model from the rain the weather shows (wetness rises within minutes in rain and dries over DRY_S after
-- it; a preset storm over a dry real road is wet: M.wetOf). The level is
-- quantised to LEVELS steps (LEVEL_HYST past a boundary: M.levelStep), and only a step change writes materials: one
-- batch, at most BATCH per frame (setField and reload each), only those whose values change, never per frame otherwise
-- (SkyCycle's stutters came from refreshing materials all the time, the plan's research note 2). Dry or the weather
-- Off: every material back to its own values (only those still holding ours).
--
-- Grip (the user, 2026-11-26: "grip should follow the weather shown in game", "yes, plus deep-water aquaplaning"):
-- the own model's wetness (the rain shown, not the snowstate, which winter.lua has itself) as a road condition, dry /
-- damp / wet (M.gripCond), handed to winter.lua at its changes only (setShown: its ground-model retune, the wetter of it
-- and the real road, its AI margins); with the setting 'Wet road grip' (weather.lua WET_GRIP) on, whether or not the wet
-- look is. The puddles shown (their alpha step) and the rain's water film go to aquaplane.lua (the player's car).
--
-- Not here: the city carriageways are terrain under the aerial photo (the layer bngEarthGroundAsphalt; winter
-- PROBES.md P10) and a terrain material change costs ~1 s (updateMaterial). Their wet look needs the block-commit route
-- (the asphalt layer's roughness set before a block's own updateMaterial) or the terrain shader route (W9): a later job.
local M = {}

M.LEVELS = 4              -- wetness steps (0 dry .. LEVELS soaked)
-- Materials written per frame during a change. A write (setField, flush, reload) costs 2-3.5 ms (the local road state
-- plan's L0, Windows and the Deck), and a city has ~600 wet-capable materials: 12 a frame made every step ~50 frames
-- 25-40 ms slower, and showers step the level a few times an hour (the 2026-11-28 lag hunt). One a frame: a step
-- rolls over ~10-30 s, which the minutes of wetting and drying hide.
M.BATCH = 1
M.LOOK_MAX = 64           -- ... and at most this many looked at a frame (those already on the step's values are skipped)
M.LEVEL_HYST = 0.04       -- a step changes only this far past its boundary (no back and forth at a boundary in showers)
M.instanceClasses = nil   -- classes whose colour is not written (roadstate.lua: their tiles' instance colour does it)
M.CHECK_S = 2             -- the wetness looked at this often
M.WET_TAU_S = 240         -- own model: wetting time constant in rain (to ~63 %)
M.DRY_S = 2700            -- own model: drying from soaked to dry after the rain without the weather's figures (45 min)
-- Drying from the weather shown (the user, 2026-11-27: yes; the snow kernel's evaporation, snow.rs 642): a soaked
-- surface holds HOLD_MM of water (the texture's, once the rain has run off) and loses it at E = the sun's term
-- (shortwave / 4000 mm/h: the Penman radiation share) + the air's (Penman's wind function 0.26 (1 + 0.54 u) mm/day per
-- hPa of vapour deficit, Magnus es). Shortwave from the sun's height and the cloud deck: Kasten & Czeplak 1980, clear
-- 910 sin(h) - 30 W/m2 x (1 - 0.75 N^3.4). The shown weather has no humidity: the dew point below the air by 8 degC
-- under a clear sky to 2 under a full deck (RH ~60 to ~90 %). A summer noon dries a soaked road in ~1 h, a cold
-- overcast day in a day; DRY_FLOOR_MMH (wind, traffic) the slowest.
M.HOLD_MM = 0.5
M.DRY_FLOOR_MMH = 0.02
M.RAIN_SOAK_MMH = 2       -- own model: this rain soaks surfaces fully
M.RESCAN_S = 30           -- while wet, new materials (tiles loaded since) looked for this often

-- Surface classes: { porosity (0 none .. 1 most: how much darker wet), gloss (0..1: how much the roughness falls) }.
M.CLASSES = {
  -- (phase C, broker wc19 / wc21 against the rain photos: a wet surface reads darker only when its colour falls well
  -- below dry, the sky's sheen outweighing a smaller drop, as on the terrain's streets; the gloss of concrete lower so
  -- the sheen does not turn it milky)
  asphalt = { 0.75, 0.75 },   -- mesh carriageways, decks, asphalt walks: dark and shiny wet
  concrete = { 0.9, 0.45 },   -- sidewalks, curbs, slabs, setts, concrete decks
  marking = { 0.1, 0.7 },     -- paint: hardly darker, glossy
  wall = { 0.25, 0.35 },      -- facades: rain wets them in streaks; a little
  roof = { 0.5, 0.6 },
  metal = { 0.0, 0.5 },
  soil = { 0.5, 0.3 },
}
-- Material names (exact) and name prefixes (patterns anchored at the start) per class.
M.NAMES = {
  road_asphalt_2lane = 'asphalt', bne_bridge_asphalt = 'asphalt', bne_eu_asphalt_walk = 'asphalt',
  repair1_west_coast_usa = 'asphalt', road_crack = 'asphalt',
  sidewalk_concrete = 'concrete', sidewalk1 = 'concrete', curbs = 'concrete', gutter1 = 'concrete',
  m_gm_concrete_plain = 'concrete', italy_sidewalk_tiles = 'concrete', italy_cobblestone = 'concrete',
  bne_highway_concrete = 'concrete', bne_bridge_concrete = 'concrete', bne_deck_concrete = 'concrete', bne_eu_curb = 'concrete',
  bne_in_kerb = 'concrete',
  tactile_indicator = 'marking', bne_eu_tactile = 'marking',
  line_white = 'marking', line_yellow = 'marking', line_dashed_long = 'marking', crossing_white = 'marking',
  roadmarkings1 = 'marking', bne_rail_xing_rubber = 'asphalt',
  m_dirt_road = 'soil', bne_dirt_gravel = 'soil', m_dirty_ground = 'soil',
  bne_truss_steel = 'metal', bne_wire = 'metal',
}
M.PREFIXES = {
  { '^bne_bld_roof', 'roof' }, { '^bne_bld_', 'wall' }, { '^bne_sidewalk_', 'concrete' }, { '^bne_eu_walk_', 'concrete' },
  { '^bne_steel_', 'metal' }, { '^bne_wear_', 'asphalt' }, { '^bne_spot_', 'asphalt' }, { '^bne_crack_', 'asphalt' },
  { '^line_', 'marking' }, { '^bne_rr_concrete', 'concrete' }, { '^bne_eui_concrete', 'concrete' },
}
-- ... and, for the materials of other sets the road tiles borrow (stock levels' sidewalks, curbs, pavers), words in the
-- name (lower case; not our terrain layers bngEarth*, not glass, lights or signs)
M.WORDS = { { 'sidewalk', 'concrete' }, { 'curb', 'concrete' }, { 'kerb', 'concrete' }, { 'pavement', 'concrete' },
  { 'paver', 'concrete' }, { 'cobble', 'concrete' }, { 'concrete', 'concrete' }, { 'asphalt', 'asphalt' },
  { 'crossing', 'marking' }, { 'marking', 'marking' } }
-- (asphaltroad_track, skidmark, tirewear: the tyres' track decals, AsphaltRoad_track_skidmarks / _tirewear. The first
-- write of new values to one of them froze the game for 12.4 s on the Steam Deck and 620 ms on Windows (one write, its
-- call 0.3 ms: the engine's next frame; broker wl2 / wl3, 2026-11-28), once per new wet step a session: the lag felt in
-- changing rain. Not a road surface: never wetted.)
M.WORDS_NOT = { 'glass', 'light', 'lamp', 'sign', 'glow', 'decal_', 'skidmark', 'tirewear', 'asphaltroad_track' }
M.NOT = { bne_bld_sky = true, bne_bld_skywin = true, bne_bld_glasshouse = true, bne_bld_lobby = true }   -- (lit windows)
M.WET_DARK = 0.85         -- a porosity-1 surface's colour at full wetness: x (1 - WET_DARK) (Lagarde's 0.2..0.5); at 0.6 the
                          -- Tokyo sidewalks hardly showed it in the broker shots (wb9), at 0.95 clearly (wb11); 0.7 with
                          -- concrete 0.6 still read pale under the sheen (wc19, wc21): concrete x 0.24, asphalt x 0.36 now
M.WET_ROUGH = 0.85        -- a gloss-1 surface's roughness falls by this share at full wetness
M.ROUGH_MIN = 0.06

-- Puddles (the skins' puddle meshes, server roadwear.puddle_chunks: the road's sags, gutters and ruts; roads.lua
-- setPuddles): drawn from PUDDLE_MIN wetness on, hidden below it (no draw at all). Their one material (bne_puddle: a
-- smooth water film, roughness 0.06, coloured as the overcast sky it mirrors: the engine gave our static meshes no sky
-- reflection at Normal, broker r9, and a dark film vanished on the wet asphalt) masks them by the atlas's depth: its alpha
-- test threshold falls as the rain fills them (the deep sag pools first, the shallow ruts last) and rises as they dry,
-- in PUDDLE_STEPS steps (one material write a step, never per frame).
-- APPROXIMATION: the sky-grey base colour (puddles.materials.json, 0.36 0.39 0.44) stands in for the sky reflection
-- the engine does not give our static meshes; physically the film is dark (~0.03) and its brightness is all
-- reflection. With a real reflection source (a later job: an environment probe, or SSR where the preset has it) the
-- base goes back to dark water. At night the grey reads a little light under the lamps.
M.PUDDLE_MIN = 0.45
M.PUDDLE_STEPS = 6
M.PUDDLE_REF = { 250, 15 }  -- the alpha threshold just shown, soaked
M.PUDDLE_MAT = 'bne_puddle'

-- Pure: the puddles' step (0 none .. PUDDLE_STEPS full) at wetness w (0..1).
function M.puddleStep(w)
  w = tonumber(w) or 0
  if w < M.PUDDLE_MIN then return 0 end
  local f = (w - M.PUDDLE_MIN) / (1 - M.PUDDLE_MIN)
  return math.max(1, math.min(M.PUDDLE_STEPS, math.floor(f * M.PUDDLE_STEPS + 0.5)))
end

-- Pure: the puddle material's alpha test threshold at a step (255: nothing drawn).
function M.puddleRef(step)
  step = tonumber(step) or 0
  if step <= 0 then return 255 end
  local a, b = M.PUDDLE_REF[1], M.PUDDLE_REF[2]
  return math.floor(a + (b - a) * (step - 1) / math.max(1, M.PUDDLE_STEPS - 1) + 0.5)
end

-- The new puddle look (the puddle plan R1, ~/bnge-tests/puddles/PLAN_FINAL.md; the setting "New puddle look",
-- weather.lua setPuddleLook, default off: M.v2). On: the wet state is wetstate.lua's integer one (the film for the look
-- and the grip, the standing water for the puddles: filled by how much it rained, BeamMP-consistent) instead of
-- wetStep / puddleStep; the level's environment map becomes a cubemap of the sky over a built-up or an open horizon
-- while wet (V2_CUBES, normalized by the scene's own sky light so it follows the time of day; R0 probe 1), and the
-- puddle material a very smooth lit sky-grey (V2_LOOK). Its alpha threshold has V2 steps (wetstate's
-- H_STEPS_UM), one material write a step and at most a step a check. Off: everything as before, nothing of it loaded.
M.v2 = false
M.V2_REF = { 250, 15 }       -- the alpha threshold at the first and the last step
-- (R1 broker shots, 2026-11-27: a dark base read as black holes by day at Normal: the engine's reflections do not reach
-- the alpha-tested puddle material, whatever the cubemap. The mirrored overcast sky as a lit grey instead: bright by
-- day like the reference photos' puddles, dark at night and dusk with the scene's light; the cubemaps still go on the
-- level's environment map for every other wet surface)
M.V2_LOOK = { base = '0.30 0.31 0.33 1', rough = '0.03', metal = '0' }
-- The old look: the material's own fields as puddles.materials.json has them (no cubemap), to put back. Not read from the
-- material: a Lua reload keeps the scene, and with it the new look on it. LEVEL_ENV: the level's own environment map.
M.V1_LOOK = { base = '0.36 0.39 0.44 1', rough = '0.06', metal = '0' }
M.LEVEL_ENV = 'BNG_Sky_01_cubemap'
M.V2_SKY_FILE = '/levels/beamng_earth/art/shapes/beamngEarth/wetsky.materials.json'
M.V2_CUBES = true            -- (false: the dark water without a cubemap: the engine's own reflections only)
-- Where the sky cubemap goes: 'env' the level's environment map (LevelInfo globalEnviromentMap: every wet surface,
-- the streets, sidewalks and cars too, while the ground is wet; R0 probe 1, a 0.5 ms write), 'material' the puddle
-- material's own (R0 probe 2, ~3.5 ms a write), or 'both'.
M.V2_ROUTE = 'both'
M.HORIZON_S = 10             -- the horizon (built-up or open) looked at this often while puddles show ...
M.HORIZON_RAYS, M.HORIZON_RAY_M, M.HORIZON_CITY = 8, 150, 4    -- ... rays round the camera; this many hits: built-up
M.SKY_OVERCAST = 0.6         -- the deck (max(low, mid) cloud share) from which the sky mirrored is the overcast one

-- Pure: the new look's alpha threshold at a step (255: nothing drawn).
function M.puddleRefV2(step, n)
  step = tonumber(step) or 0
  n = n or #require('beamngEarth/wetstate').H_STEPS_UM
  if step <= 0 then return 255 end
  local a, b = M.V2_REF[1], M.V2_REF[2]
  return math.floor(a + (b - a) * (step - 1) / math.max(1, n - 1) + 0.5)
end

-- Pure: the cubemap mirrored (bne_wetsky_<sky>_<horizon>) for a shown message (its cloud deck, its rain) and a horizon.
function M.skyCube(msg, city)
  local c = type(msg) == 'table' and type(msg.cover) == 'table' and msg.cover or {}
  local deck = math.max(tonumber(c.low) or 0, tonumber(c.mid) or 0) / 100
  local wet = type(msg) == 'table' and (tonumber(msg.rainMmH) or 0) > 0
  local sky = (wet or deck >= M.SKY_OVERCAST) and 'overcast' or 'clear'
  return 'bne_wetsky_' .. sky .. '_' .. (city and 'city' or 'open')
end

-- The own wetness as a road condition for the grip (winter.lua's slots): damp from GRIP_DAMP, wet from GRIP_WET (the
-- midpoints of CONDITION_WET's damp 0.35 and wet 0.8 around dry 0), GRIP_HYST either side of a change.
M.GRIP_DAMP = 0.18
M.GRIP_WET = 0.57
M.GRIP_HYST = 0.03

-- Pure: the grip condition (nil dry, 'damp', 'wet') of own wetness w, the last one prev.
function M.gripCond(w, prev)
  w = tonumber(w) or 0
  local h = M.GRIP_HYST
  local rank = prev == 'wet' and 2 or prev == 'damp' and 1 or 0
  -- (a step above the last condition needs h more, one at or below it h less)
  if w >= M.GRIP_WET + (rank >= 2 and -h or h) then return 'wet' end
  if w >= M.GRIP_DAMP + (rank >= 1 and -h or h) then return 'damp' end
  return nil
end

-- W1's road conditions -> wetness (0..1)
M.CONDITION_WET = { dry = 0, damp = 0.35, wet = 0.8, salt_wet = 0.8, slush = 1, wet_ice = 0.9, frost = 0.15,
  black_ice = 0.5, ice = 0.4, dusting = 0.3, loose = 0.2, packed = 0.2, packed_icy = 0.3 }

------------------------------------------------------------------------------------------
-- pure

-- Pure: the class of a material name, or nil.
function M.classOf(name)
  name = tostring(name or '')
  if M.NOT[name] then return nil end
  if M.NAMES[name] then return M.NAMES[name] end
  for _, p in ipairs(M.PREFIXES) do
    if name:find(p[1]) then return p[2] end
  end
  local l = name:lower()
  if l:find('^bngearth') then return nil end
  for _, w in ipairs(M.WORDS_NOT) do if l:find(w, 1, true) then return nil end end
  for _, w in ipairs(M.WORDS) do if l:find(w[1], 1, true) then return w[2] end end
  return nil
end

-- Pure: the wetness level (0..LEVELS) of a wetness w (0..1).
function M.levelOf(w)
  return math.max(0, math.min(M.LEVELS, math.floor((tonumber(w) or 0) * M.LEVELS + 0.5)))
end

-- Pure: the level shown at wetness w after the level prev (nil: none yet): levelOf(w), but a step away from prev only
-- once w is LEVEL_HYST past prev's boundary (a shower's wetting and the dry spells between them crossed a boundary
-- back and forth: a full rewrite each time). Dry (w 0) is always level 0.
function M.levelStep(w, prev)
  w = tonumber(w) or 0
  local k = M.levelOf(w)
  prev = tonumber(prev)
  if not prev or k == prev or w <= 0 then return k end
  if k > prev then
    return (w >= (prev + 0.5) / M.LEVELS + M.LEVEL_HYST) and k or prev
  end
  return (w <= (prev - 0.5) / M.LEVELS - M.LEVEL_HYST) and k or prev
end

-- Pure: the saturation vapour pressure (hPa) at t degC (Magnus, Alduchov & Eskridge 1996).
function M.esat(t)
  return 6.1094 * math.exp(17.625 * t / (t + 243.04))
end

-- Pure: the evaporation (mm/h) from a wet surface in env { tempC, windMs, deck (0..1), sunElev (deg) }.
function M.evapMmH(env)
  local t = tonumber(env.tempC) or 10
  local deck = math.max(0, math.min(1, tonumber(env.deck) or 0.5))
  local u = math.max(0, tonumber(env.windMs) or 2)
  local h = tonumber(env.sunElev) or -10
  local sw = math.max(0, 910 * math.sin(math.rad(h)) - 30) * (1 - 0.75 * deck ^ 3.4)
  local td = t - (8 - 6 * deck)
  local air = 0.26 * (1 + 0.54 * u) / 24 * math.max(0, M.esat(t) - M.esat(td))
  return math.max(M.DRY_FLOOR_MMH, sw / 4000 + air)
end

-- Pure: the drying rate (wetness per second) in env, or the fixed one without it.
function M.dryRate(env)
  if type(env) ~= 'table' then return 1 / M.DRY_S end
  return M.evapMmH(env) / M.HOLD_MM / 3600
end

-- Pure: one step of the own wetness model: w (0..1) after dt s of rain mmh (mm/h); env: the weather shown for the
-- drying (M.dryRate), nil: the fixed DRY_S.
function M.wetStep(w, mmh, dt, env)
  w, mmh, dt = tonumber(w) or 0, tonumber(mmh) or 0, math.max(0, tonumber(dt) or 0)
  if mmh > 0.02 then
    local target = math.min(1, 0.35 + 0.65 * mmh / M.RAIN_SOAK_MMH)
    if w < target then return w + (target - w) * (1 - math.exp(-dt / M.WET_TAU_S)) end
    return w
  end
  if w <= 0 then return 0 end
  return math.max(0, w - dt * M.dryRate(type(env) == 'function' and env() or env))
end

-- Pure: the wet values of a material from its own (colour {r, g, b, a} or nil, roughness or nil) at wetness level k:
-- colour string, roughness string (nil: that field is not written).
function M.wetValues(class, color, rough, k)
  local c = M.CLASSES[class]
  if not c then return nil, nil end
  local w = (tonumber(k) or 0) / M.LEVELS
  local col, ro = nil, nil
  if color and c[1] > 0 then
    local f = 1 - M.WET_DARK * c[1] * w
    col = string.format('%.4f %.4f %.4f %.4f', color[1] * f, color[2] * f, color[3] * f, color[4] or 1)
  end
  if c[2] > 0 then
    local r = tonumber(rough) or 1
    ro = string.format('%.4f', math.max(M.ROUGH_MIN, r * (1 - M.WET_ROUGH * c[2] * w)))
  end
  return col, ro
end

-- Pure: the terrain's wet step (0 dry, 1 damp, 2 wet) for a wetness level.
function M.terrainStep(k)
  k = tonumber(k) or 0
  if k >= 3 then return 2 elseif k >= 1 then return 1 end
  return 0
end

-- Pure: the wetness from W1's road row ({ condition, ... }), or nil.
function M.wetFromCondition(cond)
  return cond and M.CONDITION_WET[cond] or nil
end

-- Pure: the wetness shown (0..1) and its source from the setting (on), W1's road state (road: 0..1 or nil) and the own
-- rain model (own): the wetter of the two. W1's state is the REAL road at the place (Phoenix dry) while the weather shown
-- may be a preset storm: the road state alone kept the streets dry under it (the 2026-11-26 playtest: 'wet lvl=0
-- own=0.97 src=road state'); a real wet road with the sky shown clear stays wet.
function M.wetOf(on, road, own_)
  if not on then return 0, 'off' end
  own_ = tonumber(own_) or 0
  road = tonumber(road)
  if road and road >= own_ then return road, 'road state' end
  return own_, 'rain'
end

------------------------------------------------------------------------------------------
-- runtime

local own = 0             -- the own model's wetness
local level = 0           -- the level applied (or being applied)
local queue = nil         -- names left to write for the level
local orig = {}           -- name -> { class, color = {...} or nil, rough = number or nil, ours = { color, rough } }
local known = nil         -- name -> class of the materials seen (nil: not scanned)
local classes = {}        -- name -> class or false: M.classOf of every material name met (a rescan classifies new ones only)
local timer, rescan = 0, 0
local puddle = 0          -- the puddles' step applied
local gripPuddle = 0      -- the puddles' step of the water the grip may use (puddleRefGrip: aquaplane.lua)
local grip = nil          -- the grip condition handed to winter.lua (nil dry)
local road, roadPlace = nil, nil    -- W1's road wetness shown (M.roadStep) and winter.place's place it is for
M.writes, M.source = 0, 'none'
local ws = nil            -- wetstate.lua, loaded with the new look
local look = nil          -- the new look on the puddle material: { cube = the cubemap set }
local horizon = { timer = 0, city = nil, pending = nil }

-- The grip condition to winter.lua, at its changes (loading it with the first wet road).
local function setGrip(cond)
  if cond == grip then return end
  grip = cond
  local wm = package.loaded['beamngEarth/winter']
  if cond and not wm then wm = require('beamngEarth/winter') end
  if wm and wm.setShown then pcall(wm.setShown, cond) end
end

local function refOf(k) return M.v2 and M.puddleRefV2(k) or M.puddleRef(k) end
-- The puddle material's threshold at step k, and its opacity factor with it: 1, but UNSEEN while dry (warmPuddles draws
-- them then; the material's definition, puddles.materials.json, has the same two values).
M.UNSEEN = 0.5
local function factorOf(k) return k > 0 and 1 or M.UNSEEN end
-- Does a numeric field of the material hold this value (a colour: its first number)?
local function holds(m, f, want)
  local v = tonumber(tostring(m:getField(f, 0)):match('^%S+'))
  return v ~= nil and math.abs(v - want) < 0.005
end
local function hasV2(m) return holds(m, 'baseColorFactor', tonumber(M.V2_LOOK.base:match('^%S+'))) end
-- The puddle material as it should be now: the look's fields (the old look's only over the new one's), the threshold.
local LOOK_FIELDS = { { 'baseColorFactor', 'base' }, { 'roughnessFactor', 'rough' }, { 'metallicFactor', 'metal' } }
local function put(m)
  pcall(function()
    if look or hasV2(m) then
      for _, f in ipairs(LOOK_FIELDS) do m:setField(f[1], 0, (look and M.V2_LOOK or M.V1_LOOK)[f[2]]) end
      m:setField('cubemap', 0, look and look.cube or '')
    end
    m:setField('alphaRef', 0, tostring(refOf(puddle)))
    m:setField('opacityFactor', 0, tostring(factorOf(puddle)))
    m:flush()
    m:reload()
  end)
  M.writes = M.writes + 1
end

-- The level's environment map: ours (cube) while wet with the new look, the level's own back otherwise (only where ours
-- is still set: someone else's change is theirs).
local env = nil           -- { orig = the level's own map, set = ours }
local function setEnv(cube)
  local li = scenetree and scenetree.findObject('theLevelInfo')
  if not li then env = nil return end
  if cube and M.V2_CUBES and M.V2_ROUTE ~= 'material' then
    if env and env.set == cube then return end
    if not scenetree.findObject(cube) then return end
    if not env then
      local own = li:getField('globalEnviromentMap', 0)      -- (ours after a Lua reload in the rain)
      env = { orig = tostring(own):find('^bne_wetsky_') and M.LEVEL_ENV or own }
    end
    pcall(function()
      li:setField('globalEnviromentMap', 0, cube)
      if li.postApply then li:postApply() end
    end)
    env.set = cube
    M.writes = M.writes + 1
  elseif env then
    if li:getField('globalEnviromentMap', 0) == env.set then
      pcall(function()
        li:setField('globalEnviromentMap', 0, env.orig or '')
        if li.postApply then li:postApply() end
      end)
      M.writes = M.writes + 1
    end
    env = nil
  end
end

-- The new look on the puddle material, once it is loaded; the sky file's cubemaps loaded with it (never with the look
-- off).
local function applyLook(cube)
  if look then return true end
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if not m then return false end
  if M.V2_CUBES and cube and not scenetree.findObject(cube) and loadJsonMaterialsFile then
    pcall(loadJsonMaterialsFile, M.V2_SKY_FILE)
  end
  look = { cube = M.V2_CUBES and M.V2_ROUTE ~= 'env' and cube and scenetree.findObject(cube) and cube or nil }
  put(m)
  return true
end

-- A try that did not take is made again after a growing delay: t.wait s (the caller counts it down), WARM_RETRY_S at
-- the longest.
M.WARM_RETRY_S = 60
local function later(t)
  t.gap = math.min(M.WARM_RETRY_S, math.max(2 * M.CHECK_S, 2 * t.gap))
  t.wait = t.gap
end

-- The engine can put a material back to its definition when a shape loads later (winterroad.lua's check, Windows run
-- 2026-11-26): the threshold, the factor and the new look are lost, and its definition is unseen. So while the puddles
-- are drawn, at each check (CHECK_S), three fields are read back (the colour stands for all of the look) and on a
-- difference everything is written again. False: no material, or it does not keep what is written.
M.mends = 0
local function mend(lookOnly)     -- -> as it should be (now), written
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if not m then return false, false end
  local function kept()
    return holds(m, 'alphaRef', refOf(puddle)) and holds(m, 'opacityFactor', factorOf(puddle)) and hasV2(m) == (look ~= nil)
  end
  if kept() then return true, false end
  if lookOnly then return false, false end
  put(m)
  M.mends = M.mends + 1
  return kept(), true
end
-- In the rain: written at once, then ever less often (a write costs a reload) until a check finds it as it should be. A
-- new step and another look start afresh. A missing material is only looked for: its first write is not delayed.
local function newAgain() return { gap = 0, wait = 0 } end
local again = newAgain()
local function mendRain(dt)
  if puddle == 0 then return end
  again.wait = again.wait - dt
  local ok, wrote = mend(again.wait > 0)
  if wrote then later(again) elseif ok then again = newAgain() end
end

local function restoreLook()
  puddle = math.min(puddle, M.PUDDLE_STEPS)      -- (the old steps again)
  setEnv(nil)
  local was = look
  look = nil
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if m and (was or hasV2(m)) then put(m) end
end

local function setCube(cube)
  if M.V2_ROUTE == 'env' then return end
  if not (look and M.V2_CUBES and cube) or look.cube == cube then return end
  local m = scenetree.findObject(M.PUDDLE_MAT)
  if not (m and scenetree.findObject(cube)) then return end
  look.cube = cube
  put(m)
end

-- Is the camera among buildings? HORIZON_RAYS level rays from 2 m over it, HORIZON_CITY of them hitting within
-- HORIZON_RAY_M.
local function cityAround()
  local cam = rawget(_G, 'core_camera')
  local p = cam and cam.getPosition and cam.getPosition()
  if not (p and type(castRayStatic) == 'function') then return nil end
  local hits = 0
  for k = 0, M.HORIZON_RAYS - 1 do
    local a = 2 * math.pi * k / M.HORIZON_RAYS
    local d = castRayStatic(vec3(p.x, p.y, p.z + 2), vec3(math.cos(a), math.sin(a), 0), M.HORIZON_RAY_M)
    if d and d < M.HORIZON_RAY_M then hits = hits + 1 end
  end
  return hits >= M.HORIZON_CITY
end

-- The puddles to step k: the material's threshold, then shown or hidden (roads.lua setPuddles).
local function setPuddles(k)
  if k == puddle then return end
  puddle, again = k, newAgain()
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if m then put(m) end
  local roads = package.loaded['beamngEarth/roads']
  if roads and roads.setPuddles then pcall(roads.setPuddles, k > 0) end
end

-- The puddles' shaders built before the first rain (tq 757). The puddle material's shaders and driver pipelines are its
-- own, and the engine builds them when a view draws it for the first time, with the game waiting, unless its shader
-- cache has them: on the Steam Deck with an empty cache the first rain froze for 1.6-1.8 s seen from the driver's seat
-- (the mirrors draw with more shaders), 0.3 s from outside; every later rain nothing. This happens once per empty
-- shader cache, and it is moved, not removed: while it is dry the puddles are drawn unseen once per kind of view,
-- outside while the world loads, the cabin when the camera first goes there (that first look builds the engine's own
-- shaders for the mirrors anyway, and takes that much longer).
-- Unseen: the shader keeps a pixel when opacity factor x atlas - alphaRef / 255 >= 0 (the game's defaultMat.hlsl
-- processLayers, permutations.h.hlsl processVisibility). At alphaRef 255 alone the atlas's full texels stay (0 is not
-- below 0), and an atlas capped at 254 has such texels again after its BC4 encoding. With the factor UNSEEN no texel,
-- mip or encoding error comes near 1. The factor and the threshold are numbers in the material's buffer, no shader
-- define (MFT_*) is made of them: the same shaders as the real puddles'. An engine that has no such field or does not
-- keep it: no warm-up (warm.off), better the stall than grey blobs on dry roads. Looked at again at each check (mend).
-- A view is done after WARM_N checks (CHECK_S) with a puddle tile where the view draws it (roads.puddleAhead) and no
-- freeze since the check before (one long frame is one draw, whatever its seconds), and once the load is over; a try
-- ends after WARM_MAX checks, all of a level's after WARM_ALL. No puddle there, or no material yet: looked for again ever
-- less often (later), but at each check while the world loads. Nothing at all once both views are done.
M.WARM_N, M.WARM_MAX, M.WARM_ALL = 4, 30, 120
M.WARM_REACH_M = 80
local function newWarm() return { done = {}, view = nil, n = 0, try = 0, all = 0, wait = 0, gap = 0, last = nil, off = nil } end
local warm = newWarm()
local function endWarm()
  if not warm.view then return end
  warm.view = nil
  local roads = package.loaded['beamngEarth/roads']
  if puddle == 0 and roads and roads.setPuddles then pcall(roads.setPuddles, false) end
end
-- Is a puddle tile where the camera draws it (from the seat: behind too, for the mirrors)?
local function warmNear(view)
  local roads, cam = package.loaded['beamngEarth/roads'], rawget(_G, 'core_camera')
  if not (roads and roads.puddleAhead and cam and cam.getPosition and cam.getForward) then return false end
  local ok, yes = pcall(function()
    return roads.puddleAhead(cam.getPosition(), cam.getForward(), M.WARM_REACH_M, view == 'cabin')
  end)
  return ok and yes == true
end
-- The puddle material so that no pixel of it passes; false: not (yet) possible.
local function makeUnseen()
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if not m then return false end
  if not tonumber(m:getField('opacityFactor', 0)) then warm.off = 'no factor' return false end
  -- (the new look first: its own cubemap makes other shaders)
  if M.v2 and not applyLook(M.skyCube(nil, true)) then return false end
  if not mend() then warm.off = 'factor not kept' return false end
  return true
end
local function warmPuddles(on, dt)
  if not on or puddle > 0 then endWarm() return end       -- (rain: shown by setPuddles from now on)
  if warm.off or (warm.done.out and warm.done.cabin) then return end
  local okv, cabin = pcall(function() return require('beamngEarth/ambience').cabinCam() end)
  local view = okv and cabin and 'cabin' or 'out'
  local lp = package.loaded['beamngEarth/loadprogress']
  local loading = lp and lp.active() or false
  if view ~= warm.last then warm.last, warm.wait, warm.gap = view, 0, 0 end     -- (another view: looked at now)
  if warm.view then
    warm.all = warm.all + 1
    local ok, wrote = mend()
    if not ok then                                        -- (visible, or the material gone: hidden)
      if wrote then warm.off = 'factor not kept' end
      endWarm()
      return
    end
    if wrote then warm.n = 0 end                          -- (drawn without its look meanwhile: looked at from the start)
    if warm.view ~= view then                             -- (the new view from its start)
      if warm.done[view] or warm.all >= M.WARM_ALL then endWarm() else warm.view, warm.n, warm.try = view, 0, 0 end
      return
    end
    warm.try = warm.try + 1
    if dt < 2 * M.CHECK_S and warmNear(view) then warm.n = warm.n + 1 end
    local over = warm.try >= M.WARM_MAX or warm.all >= M.WARM_ALL
    if over or (warm.n >= M.WARM_N and not loading) then
      if warm.n >= M.WARM_N then warm.done[view] = true else warm.wait, warm.gap = M.WARM_RETRY_S, M.WARM_RETRY_S end
      endWarm()
    end
    return
  end
  if warm.done[view] or warm.all >= M.WARM_ALL then return end
  warm.wait = warm.wait - dt
  if warm.wait > 0 then return end
  if not (warmNear(view) and makeUnseen()) then
    if loading then warm.wait, warm.gap = 0, 0 else later(warm) end
    return
  end
  warm.view, warm.n, warm.try = view, 0, 0
  local roads = package.loaded['beamngEarth/roads']
  if roads.setPuddles then pcall(roads.setPuddles, true) end
end
-- (the probes) what the warm-up has done, and how often the material had to be written again: 'out+ cabin-
-- drawing=cabin 2/5 of 9 mended=0'
function M.warmLine()
  return string.format('out%s cabin%s drawing=%s %d/%d of %d mended=%d%s', warm.done.out and '+' or '-',
    warm.done.cabin and '+' or '-', tostring(warm.view), warm.n, warm.try, warm.all, M.mends, warm.off and ' off: ' .. warm.off or '')
end

local function parse(s)
  local t = {}
  for v in tostring(s or ''):gmatch('[-%d%.eE]+') do t[#t + 1] = tonumber(v) end
  return #t >= 3 and t or nil
end

local function scan()
  known = {}
  for _, nm in ipairs((scenetree.findClassObjects and scenetree.findClassObjects('Material')) or {}) do
    local cls = classes[nm]
    if cls == nil then cls = M.classOf(nm) or false; classes[nm] = cls end
    if cls then known[nm] = cls end
  end
end

-- The order a step writes in: the streets first (asphalt, concrete, markings), then the rest; by name within a class.
-- (The queue is used from its end.)
local FIRST = { asphalt = 1, concrete = 2, marking = 3 }
local function rankOf(name)
  local c = (known and known[name]) or (orig[name] and orig[name].class)
  return FIRST[c] or 9
end
local function queueSort(a, b)
  local ra, rb = rankOf(a), rankOf(b)
  if ra ~= rb then return ra > rb end
  return a > b
end

function M.copyDryFields(name, source, copy)
  -- Old tiles may survive reconnect. When local ownership ends, the clone
  -- follows the same global wet-look class as its source.
  M.NAMES['bne_rs_local_' .. name] = M.classOf(name)
  local o = orig[name]
  if not o then return end
  if o.ours.color and source:getField('baseColorFactor', 0) == o.ours.color then
    copy:setField('baseColorFactor', 0, table.concat(o.color, ' '))
  end
  if o.ours.rough and source:getField('roughnessFactor', 0) == o.ours.rough then
    copy:setField('roughnessFactor', 0, tostring(o.rough or 1))
  end
end

local function writeOne(name, k)
  local m = scenetree.findObject(name)
  if not m then orig[name] = nil return end
  local o = orig[name]
  if not o then
    if k == 0 then return end
    local rough = tonumber(m:getField('roughnessFactor', 0))
    -- (no factor set: the engine's default white, so the colour map is darkened too)
    o = { class = known[name], color = parse(m:getField('baseColorFactor', 0)) or { 1, 1, 1, 1 }, rough = rough, ours = {} }
    orig[name] = o
  end
  local changed = false
  if k == 0 then
    -- back to its own values, only where it still holds ours (someone else's change is theirs)
    if o.ours.color and m:getField('baseColorFactor', 0) == o.ours.color and o.color then
      m:setField('baseColorFactor', 0, string.format('%.4f %.4f %.4f %.4f', o.color[1], o.color[2], o.color[3], o.color[4] or 1))
      changed = true
    end
    if o.ours.rough and m:getField('roughnessFactor', 0) == o.ours.rough then
      m:setField('roughnessFactor', 0, string.format('%.4f', o.rough or 1))
      changed = true
    end
    orig[name] = nil
  else
    -- (a field already holding this step's value is not set again: a material with nothing to change is not reloaded)
    local col, ro = M.wetValues(o.class, o.color, o.rough, k)
    if col and not (o.ours.colorK == k and m:getField('baseColorFactor', 0) == o.ours.color) then
      m:setField('baseColorFactor', 0, col); o.ours.color = m:getField('baseColorFactor', 0); o.ours.colorK = k; changed = true
    end
    if ro and not (o.ours.roughK == k and m:getField('roughnessFactor', 0) == o.ours.rough) then
      m:setField('roughnessFactor', 0, ro); o.ours.rough = m:getField('roughnessFactor', 0); o.ours.roughK = k; changed = true
    end
  end
  if changed then
    m:flush()          -- (seasonlook.lua's order: flush, then reload)
    m:reload()
    M.writes = M.writes + 1
  end
  return changed
end

local function startLevel(k)
  if not known or k > 0 then scan() end
  level = k
  -- the terrain's paved layers (the city carriageways) follow at the next block swap (terrain.lua setWet: 0 dry, 1 damp,
  -- 2 wet)
  local ter = package.loaded['beamngEarth/terrain']
  if ter and ter.setWet then pcall(ter.setWet, M.terrainStep(k)) end
  queue = {}
  if k == 0 then
    for name in pairs(orig) do queue[#queue + 1] = name end
  else
    for name in pairs(known) do queue[#queue + 1] = name end
  end
  table.sort(queue, queueSort)
  if #queue == 0 then queue = nil end
end

local ordinaryClass, ordinaryWrite = M.classOf, writeOne

function M.setInstanceClasses(owns)
  if M.instanceClasses == owns then return end
  M.instanceClasses = owns
  M.classOf, writeOne = ordinaryClass, ordinaryWrite
  if owns then
    M.classOf = function(name)
      if not owns(name) then return ordinaryClass(name) end
      local base = name:match('^bne_rs_local_(.+)$') or name
      local cls = ordinaryClass(base)
      if not cls then
        cls = name:match('^bne_rs_deck_') and 'asphalt' or name:match('^bne_rs_walk_') and 'concrete'
          or name:match('^bne_rs_line_') and 'marking'
      end
      if cls then
        local key = 'roadstate_' .. cls
        M.CLASSES[key] = M.CLASSES[key] or { 0, M.CLASSES[cls][2] }
        return key
      end
    end
    writeOne = function(name, k)
      -- A retained alias may already carry a global tint after reconnect.
      -- Release it through the ordinary queued writer before its first local step.
      if owns(name) and orig[name] and orig[name].ours.color then ordinaryWrite(name, 0) end
      ordinaryWrite(name, k)
    end
  end
  classes = {}
  for name, o in pairs(orig) do o.class = M.classOf(name) or o.class end
  if level > 0 then startLevel(level) end
end

-- W1's road condition under the car ('dry', 'wet', 'packed' ...), or nil without a road surface state: winter.lua's
-- stableRow (a wet film the same on every plow class: no flip of the whole scene at a turn onto another street).
local function winterCond()
  local wm = package.loaded['beamngEarth/winter']
  if not (wm and wm._state) then return nil end
  local ok, state, cls = pcall(wm._state)
  if not ok or type(state) ~= 'table' or type(state.roads) ~= 'table' then return nil end
  local row
  if wm.stableRow then row = wm.stableRow(state.roads, tonumber(cls) or 2)
  else row = state.roads[(tonumber(cls) or 2) + 1] end
  return type(row) == 'table' and row[1] or nil
end

-- W1's wetness of the road under the car (nil without a road surface state) and the place it is for (winter.place).
local function winterWet()
  local wm = package.loaded['beamngEarth/winter']
  local ok, place = pcall(function() return wm and wm.place and wm.place() or 0 end)
  return M.wetFromCondition(winterCond()), ok and place or 0
end

-- Pure: W1's road wetness as shown after dt s, w moving toward the state's (target): wetting as the rain model does
-- (WET_TAU_S), drying at DRY_S. A new state each UTC hour (wet, then damp, then dry as the film dries) used to switch
-- every wet material and the terrain's carriageways at once; now they follow over minutes.
function M.roadStep(w, target, dt)
  w, target, dt = tonumber(w) or 0, tonumber(target) or 0, math.max(0, tonumber(dt) or 0)
  if target > w then return w + (target - w) * (1 - math.exp(-dt / M.WET_TAU_S)) end
  return math.max(target, w - dt / M.DRY_S)
end

-- The new look's check (every CHECK_S): the wet state synced to the weather shown (src(): weather.lua's wetInputs),
-- the puddles' step from its standing water (none under snow and ice), the cubemap by the sky and the horizon.
local function checkV2(on, gripOn, src, dt)
  ws = ws or require('beamngEarth/wetstate')
  local ctx = (on or gripOn) and src and src() or nil
  if ctx then
    ws.sync(ctx.msg, ctx.src, ctx.key, ctx.hist, ctx.lat, ctx.lon, ctx.snap)
  else
    ws.reset()           -- (both off, or the weather off: no memory of the rain kept, as the own model)
  end
  own = ws.wetness()
  local step = on and select(1, ws.puddleStep(winterCond(), ctx and ctx.tC)) or 0
  if on and (own > 0 or step > 0 or puddle > 0) then
    -- the horizon: looked at every HORIZON_S while wet; the cubemap follows a class seen twice in a row
    horizon.timer = horizon.timer + dt
    if horizon.city == nil or horizon.timer >= M.HORIZON_S then
      horizon.timer = 0
      local c = cityAround()
      if c ~= nil then
        if horizon.city == nil then horizon.city = c
        elseif c ~= horizon.city then
          if horizon.pending == c then horizon.city, horizon.pending = c, nil else horizon.pending = c end
        else horizon.pending = nil end
      end
    end
    local cube = M.skyCube(ctx and ctx.msg, horizon.city ~= false)
    if applyLook(cube) then setCube(cube) end
    setEnv(cube)
  else
    setEnv(nil)
  end
  return step
end

-- Every frame from weather.lua while the weather is on or a wet look is applied: rainMmH = the rain shown (mm/h, its
-- intensity included; 0 with the weather off), on = the wet look's setting, gripOn = the grip's (weather.lua
-- WET_GRIP), src = with the new look, a function giving the weather shown for wetstate (weather.lua's wetInputs), env =
-- the weather shown for the own model's drying (weather.lua's dryEnv: a function, called only while it dries).
-- Returns true while it has work, a look applied or a wet grip.
function M.update(dt, rainMmH, on, gripOn, src, env)
  dt = tonumber(dt) or 0
  if queue then
    -- (the checks go on meanwhile; a new step restarts the queue, and what is already on it is skipped)
    local wrote, looked = 0, 0
    while wrote < M.BATCH and looked < M.LOOK_MAX do
      local name = table.remove(queue)
      if not name then break end
      looked = looked + 1
      local ok, did = pcall(writeOne, name, level)
      if ok and did then wrote = wrote + 1 end
    end
    if #queue == 0 then queue = nil end
  end
  timer, rescan = timer + dt, rescan + dt
  if timer < M.CHECK_S then
    return queue ~= nil or level > 0 or own > 0 or grip ~= nil or puddle > 0 or warm.view ~= nil
  end
  local step = nil
  local dtCheck = timer
  if M.v2 then
    step = checkV2(on, gripOn, src, timer)
  else
    own = (on or gripOn) and M.wetStep(own, rainMmH, timer, env) or 0      -- (both off: no memory of the rain kept)
  end
  timer = 0
  setGrip(gripOn and M.gripCond(own, grip) or nil)
  -- W1's road wetness: a new place's at once (a teleport: not the last place's drying), one place's over minutes
  local target, at = winterWet()
  if target == nil then
    road, roadPlace = nil, nil
  elseif road == nil or at ~= roadPlace then
    road, roadPlace = target, at
  else
    road = M.roadStep(road, target, dtCheck)
  end
  local w, wsrc = M.wetOf(on, road, own)
  M.source = wsrc
  setPuddles(step or M.puddleStep(w))
  mendRain(dtCheck)
  warmPuddles(on, dtCheck)
  -- (aquaplaning's water: the old look's server road wetness only while the server's rain film may set the grip,
  -- winter.serverWet / weather.serverWetGrip; else the own model's, the rain shown. The puddles drawn keep the raw rows.
  -- The new look's step is the wet state of the weather shown already. Codex r279-round2 P2)
  local wm = package.loaded['beamngEarth/winter']
  if step or road == nil or not (wm and wm.serverWet) or wm.serverWet() then gripPuddle = step or M.puddleStep(w)
  else gripPuddle = M.puddleStep((M.wetOf(on, nil, own))) end
  local k = M.levelStep(w, level)
  if k ~= level then
    startLevel(k)
  elseif k > 0 and rescan >= M.RESCAN_S and not queue then
    rescan = 0
    local before = known
    scan()
    queue = {}
    for name in pairs(known) do if not (before and before[name]) or not orig[name] then queue[#queue + 1] = name end end
    table.sort(queue, queueSort)
    if #queue == 0 then queue = nil end
  end
  return M.active()
end

-- The new puddle look on or off (weather.lua, the setting): off puts the material's own values back at once and the
-- old model takes over at the next check (from the film the new one had reached).
function M.setV2(on)
  on = on and true or false
  if on == M.v2 then return end
  M.v2 = on
  endWarm()
  warm, again = newWarm(), newAgain()      -- (the other look's shaders)
  if not on then
    restoreLook()
    if ws then ws.reset() end
  else
    horizon = { timer = 0, city = nil, pending = nil }
    local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)     -- (the threshold on the new steps at the next change)
    if m and puddle > 0 then put(m) end
  end
  timer = M.CHECK_S          -- (checked at the next update)
end

-- One line on what is wet (the probes' overlay, the console): materials written per class and a few names.
function M.debugLine()
  local per, names = {}, {}
  for name, o in pairs(orig) do
    per[o.class or '?'] = (per[o.class or '?'] or 0) + 1
    if #names < 6 then names[#names + 1] = name end
  end
  local parts = {}
  for k, n in pairs(per) do parts[#parts + 1] = k .. '=' .. n end
  table.sort(parts)
  table.sort(names)
  return string.format('wet lvl=%d own=%.2f src=%s grip=%s puddles=%d writes=%d %s | %s', level, own, tostring(M.source),
    tostring(grip), puddle, M.writes,
    table.concat(parts, ' '), table.concat(names, ' '))
end

-- The names written of one class, sorted (the probes).
function M.debugNames(class)
  local out = {}
  for name, o in pairs(orig) do if o.class == class then out[#out + 1] = name end end
  table.sort(out)
  return table.concat(out, ' ')
end

function M.level() return level end
-- Is anything of the look, the grip or the road wetness still applied (update's answer, read from the state: weather.lua
-- after an update that threw, tq265)?
function M.active()
  return level > 0 or own > 0 or queue ~= nil or grip ~= nil or puddle > 0 or (M.v2 and ws ~= nil and ws.active())
    or (road or 0) > 0 or warm.view ~= nil
end
function M.wetness() return own end
function M.roadWetness() return road end      -- (W1's road wetness shown, nil: none)
function M.grip() return grip end
-- The puddles' alpha threshold shown now (255: none; aquaplane.lua's water depth in them).
function M.puddleRefShown() return refOf(puddle) end
-- The puddles' threshold of the water the grip may use (aquaplane.lua; 255: none): puddleRefShown's, but the old look's
-- server road wetness left out while the server's rain film may not set the grip (a preset, a guest, Codex r279-round2).
function M.puddleRefGrip() return refOf(math.min(gripPuddle, puddle)) end

-- The level goes: nothing to restore (the materials load again with the next level); state cleared.
function M.reset()
  own, level, queue, orig, known, timer, rescan, puddle, gripPuddle = 0, 0, nil, {}, nil, 0, 0, 0, 0
  classes = {}
  road, roadPlace = nil, nil
  look, horizon, env = nil, { timer = 0, city = nil, pending = nil }, nil   -- (the material and the level info load again)
  warm, again = newWarm(), newAgain()
  if ws then ws.reset() end
  setGrip(nil)
  local roads = package.loaded['beamngEarth/roads']
  if roads and roads.setPuddles then pcall(roads.setPuddles, false) end      -- (the next level's puddles made hidden)
end

-- A teleport: the rain's memory stays behind (the user, 2026-11-27: "roads stay wet if you teleport to a place with
-- different weather"); the next check (now) dries the look, the puddles and the grip unless the new place's real road
-- state says wet, and its own rain wets them again within minutes (WET_TAU_S).
function M.onTeleport()
  own = 0
  road, roadPlace = nil, nil   -- (the road state's wetness: the state's own at once, not drying from the last place's)
  timer = M.CHECK_S
  -- (the new puddle look: wetstate's real-weather memory too, the same way; a preset's or the BeamMP host's stays)
  if ws then ws.onTeleport() end
end

-- Off now (the setting, weather Off): every material back at once.
function M.restoreAll()
  for name in pairs(orig) do pcall(writeOne, name, 0) end
  orig, queue, level = {}, nil, 0
  setPuddles(0)
  endWarm()
  restoreLook()
  if ws then ws.reset() end
  local ter = package.loaded['beamngEarth/terrain']
  if ter and ter.setWet then pcall(ter.setWet, 0) end
end

M._setOwn = function(w) own = w end      -- (tests)

return M
