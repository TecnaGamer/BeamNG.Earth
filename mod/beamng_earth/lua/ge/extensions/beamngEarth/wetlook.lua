-- BeamNG.Earth: the wet look of our meshes (the weather plan 4.4 item 6; weather phase B): sidewalks, curbs, markings,
-- mesh roads and bridge decks, buildings and roofs go darker and glossier while the ground is wet (Lagarde's wet
-- surfaces: a porous surface darkens as water fills its pores, every surface's roughness falls as a water film forms;
-- screen-space reflections, where the player has them, then show the lamps and the sky in it).
--
-- How wet: the wetter of winter W1's road surface state when the server sends one (beamngEarth/winter's snowstate: the
-- road class under the car, its condition dry / damp / wet / salt_wet / slush ...; BNE_WET_ROADS: the REAL road) and this
-- module's own model from the rain the weather shows (wetness rises within minutes in rain and dries over DRY_S after
-- it; a preset storm over a dry real road is wet: M.wetOf). The level is
-- quantised to LEVELS steps, and only a step change writes materials: one batch, at most BATCH per frame (setField and
-- reload each), never per frame otherwise (SkyCycle's stutters came from refreshing materials all the time, the plan's
-- research note 2). Dry or the weather Off: every material back to its own values (only those still holding ours).
--
-- Grip (the user, 2026-11-26: "grip should follow the weather shown in game", "yes, plus deep-water aquaplaning"):
-- the own model's wetness (the rain shown, not the snowstate, which winter.lua has itself) as a road condition, dry /
-- damp / wet (M.gripCond), handed to winter.lua at its changes only (setShown: its ground-model retune, the wetter of it
-- and the real road, its AI margins); with the setting 'Wet roads' (weather.lua WET_GRIP) on, whether or not the wet
-- look is. The puddles shown (their alpha step) and the rain's water film go to aquaplane.lua (the player's car).
--
-- Not here: the city carriageways are terrain under the aerial photo (the layer bngEarthGroundAsphalt; winter
-- PROBES.md P10) and a terrain material change costs ~1 s (updateMaterial). Their wet look needs the block-commit route
-- (the asphalt layer's roughness set before a block's own updateMaterial) or the terrain shader route (W9): a later job.
local M = {}

M.LEVELS = 4              -- wetness steps (0 dry .. LEVELS soaked)
M.BATCH = 12              -- materials written per frame during a change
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
  bne_highway_concrete = 'concrete', bne_bridge_concrete = 'concrete', bne_eu_curb = 'concrete',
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
M.WORDS_NOT = { 'glass', 'light', 'lamp', 'sign', 'glow', 'decal_' }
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
local timer, rescan = 0, 0
local puddle = 0          -- the puddles' step applied
local grip = nil          -- the grip condition handed to winter.lua (nil dry)
M.writes, M.source = 0, 'none'

-- The grip condition to winter.lua, at its changes (loading it with the first wet road).
local function setGrip(cond)
  if cond == grip then return end
  grip = cond
  local wm = package.loaded['beamngEarth/winter']
  if cond and not wm then wm = require('beamngEarth/winter') end
  if wm and wm.setShown then pcall(wm.setShown, cond) end
end

-- The puddles to step k: the material's threshold, then shown or hidden (roads.lua setPuddles).
local function setPuddles(k)
  if k == puddle then return end
  puddle = k
  local m = scenetree and scenetree.findObject(M.PUDDLE_MAT)
  if m then
    pcall(function()
      m:setField('alphaRef', 0, tostring(M.puddleRef(k)))
      m:flush()
      m:reload()
    end)
    M.writes = M.writes + 1
  end
  local roads = package.loaded['beamngEarth/roads']
  if roads and roads.setPuddles then pcall(roads.setPuddles, k > 0) end
end

local function parse(s)
  local t = {}
  for v in tostring(s or ''):gmatch('[-%d%.eE]+') do t[#t + 1] = tonumber(v) end
  return #t >= 3 and t or nil
end

local function scan()
  known = {}
  for _, nm in ipairs((scenetree.findClassObjects and scenetree.findClassObjects('Material')) or {}) do
    local cls = M.classOf(nm)
    if cls then known[nm] = cls end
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
    local col, ro = M.wetValues(o.class, o.color, o.rough, k)
    if col then m:setField('baseColorFactor', 0, col); o.ours.color = m:getField('baseColorFactor', 0); changed = true end
    if ro then m:setField('roughnessFactor', 0, ro); o.ours.rough = m:getField('roughnessFactor', 0); changed = true end
  end
  if changed then
    m:flush()          -- (seasonlook.lua's order: flush, then reload)
    m:reload()
    M.writes = M.writes + 1
  end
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
  table.sort(queue)
end

-- W1's wetness of the road under the car, or nil without a road surface state.
local function winterWet()
  local wm = package.loaded['beamngEarth/winter']
  if not (wm and wm._state) then return nil end
  local ok, state, cls = pcall(wm._state)
  if not ok or type(state) ~= 'table' or type(state.roads) ~= 'table' then return nil end
  local row = state.roads[(tonumber(cls) or 2) + 1]
  return type(row) == 'table' and M.wetFromCondition(row[1]) or nil
end

-- Every frame from weather.lua while the weather is on or a wet look is applied: rainMmH = the rain shown (mm/h, its
-- intensity included; 0 with the weather off), on = the wet look's setting, gripOn = the grip's (weather.lua
-- WET_GRIP). Returns true while it has work, a look applied or a wet grip.
function M.update(dt, rainMmH, on, gripOn, env)
  dt = tonumber(dt) or 0
  if queue then
    for _ = 1, M.BATCH do
      local name = table.remove(queue)
      if not name then break end
      pcall(writeOne, name, level)
    end
    if #queue == 0 then queue = nil end
    return true
  end
  timer, rescan = timer + dt, rescan + dt
  if timer < M.CHECK_S then return level > 0 or own > 0 or grip ~= nil end
  own = (on or gripOn) and M.wetStep(own, rainMmH, timer, env) or 0      -- (both off: no memory of the rain kept)
  timer = 0
  setGrip(gripOn and M.gripCond(own, grip) or nil)
  local w, src = M.wetOf(on, winterWet(), own)
  M.source = src
  setPuddles(M.puddleStep(w))
  local k = M.levelOf(w)
  if k ~= level then
    startLevel(k)
  elseif k > 0 and rescan >= M.RESCAN_S then
    rescan = 0
    local before = known
    scan()
    queue = {}
    for name in pairs(known) do if not (before and before[name]) or not orig[name] then queue[#queue + 1] = name end end
    if #queue == 0 then queue = nil end
  end
  return level > 0 or own > 0 or queue ~= nil or grip ~= nil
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
function M.wetness() return own end
function M.grip() return grip end
-- The puddles' alpha threshold shown now (255: none; aquaplane.lua's water depth in them).
function M.puddleRefShown() return M.puddleRef(puddle) end

-- The level goes: nothing to restore (the materials load again with the next level); state cleared.
function M.reset()
  own, level, queue, orig, known, timer, rescan, puddle = 0, 0, nil, {}, nil, 0, 0, 0
  setGrip(nil)
  local roads = package.loaded['beamngEarth/roads']
  if roads and roads.setPuddles then pcall(roads.setPuddles, false) end      -- (the next level's puddles made hidden)
end

-- Off now (the setting, weather Off): every material back at once.
function M.restoreAll()
  for name in pairs(orig) do pcall(writeOne, name, 0) end
  orig, queue, level = {}, nil, 0
  setPuddles(0)
  local ter = package.loaded['beamngEarth/terrain']
  if ter and ter.setWet then pcall(ter.setWet, 0) end
end

M._setOwn = function(w) own = w end      -- (tests)

return M
