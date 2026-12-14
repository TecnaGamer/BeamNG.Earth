-- Night lighting (the user, 2026-10-27: "work on night lighting"; GitHub #3): after dusk the buildings' windows light
-- up. Their materials carry night emissive maps (tools/build_night_windows.py: about half the plaster sheet's windows,
-- the curtain walls and shopfronts with some bays dimmed), dark by day (emissiveFactor 0 in buildings.materials.json);
-- this turns them on and off with the stock environment's own day / night (core_environment.getLightState, the switch
-- the stock maps' night lights follow), checked every CHECK_S, and swaps the window maps for fewer lit windows late at
-- night (M.MAPS): a material set again only when something changes, a few times a night, no per-frame cost.
local M = {}

M.CHECK_S = 1.0
-- the materials and their night glow (emissive factor, nits: West Coast USA's highrise windows glow at 200)
M.MATERIALS = {
  bne_fr_house_glass_lit = { '1 0.82 0.60', 60 },
  bne_bld_facade = { '1 1 1', 200 },
  -- (offices: 150 nits drew Manhattan's curtain-wall towers as white lanterns, TGForever Discord 2026-10-28)
  bne_bld_office = { '0.95 0.97 1', 70 },
  -- (shopfronts: their whole band lights up; at 320 nits, then 90, a grey-white strip along every street)
  bne_bld_shop = { '1 0.80 0.58', 30 },
  -- the skyline's walls (buildings.py _sky_mesh, tools/build_sky_windows.py: 1-3 miles off)
  bne_bld_sky = { '1 1 1', 200 },
  bne_bld_skywin = { '1 1 1', 200 },     -- (the same walls with day windows: the far packs' sky style)
  -- the street lamps' lenses (furniture.py G_LENS; tools/build_lamp_lens.py): sodium-warm, bright
  bne_lamp_lens = { '1 0.66 0.33', 4000, streetLamp = true },
  bne_fr_glass = { '1 0.68 0.12', 900, streetLamp = true },
  -- the Eiffel Tower's lamps (server landmarks.py, on its lattice: its iron stays dark): its gold lighting since 1985,
  -- sodium-warm points of light all night, static (no sparkle: the hourly light show is not drawn)
  bne_lm_lamp = { '1 0.72 0.36', 1500 },
  -- ... and the Colosseum's (in its arches and along its storeys' edges: its stone, bne_lm_stone, stays dark). The
  -- floodlit stone (the Arc de Triomphe, Big Ben): warm white and dim, as their floodlights wash them; Big Ben's dials,
  -- lit from behind: whiter
  bne_lm_floodlit = { '1 0.86 0.66', 25 },
  bne_lm_dial = { '1 0.97 0.88', 160 },
  -- the apron masts' pools of light on the ground (airsideprops.py G_POOL; tools/build_apron_glow.py): a flat, soft-edged
  -- glow, added to the ground's own colour; warm white, as the masts' floodlights (APRON_MAST)
  bne_apron_pool = { '1 0.86 0.62', 18 },
}
-- the street lamps' far glow balls (tools/build_lamp_glow.py, nearest first: bne_lamp_glow0 ..): each carries the
-- lens's light over its disc, so a far lamp dims with its distance squared, down to 25 nits (all at the lens's 4000
-- nits, the far balls bloomed into blobs; the user, 2026-11-07: "look blown out from afar"; a 200-nit floor, the lit
-- windows', kept the skyline's lamps too bright, 2026-11-08)
M.GLOW_NITS = { 20400, 7970, 3020, 1160, 454, 169, 66.6, 26 }
for k, nits in ipairs(M.GLOW_NITS) do
  M.MATERIALS['bne_lamp_glow' .. (k - 1)] = { M.MATERIALS.bne_lamp_lens[1], nits, streetLamp = true }
end
-- the airfield lights' glow balls (tools/build_airfield_lights.py: server airfieldlights.py's rows in the groups
-- afl_<colour>, the same balls as the lamps' glow at 0.9 of their size, bne_afl_<colour>0 ..; AFL_SCALE there): each
-- colour's emissive colour, the balls' light the lamps' by AFL_NITS_FACTOR (a runway's fittings are dimmer than a sodium head, and
-- there are thousands of them in a row); the groups are on at night with the lamps' glow (AFL_GROUPS, below)
M.AFL_COLOURS = { white = '1 0.95 0.85', green = '0.2 1 0.35', red = '1 0.12 0.08', blue = '0.2 0.4 1', yellow = '1 0.75 0.15' }
-- (0.7 read as specks from a car's height at Brisbane, 2026-11-14; 1.3 still pinpoints from 100 m off at night, with the
-- balls at 0.6 of the lamps': "make all the lights a bit brighter and larger, the ground based ones", 2026-11-17)
M.AFL_NITS_FACTOR = 2.0
-- by colour, on top: a runway's edge, threshold and end lights are high intensity, far brighter than the taxiways'
-- blue edge lights (Brisbane at dusk, 2026-11-12: the runway's white read fainter than the blue)
M.AFL_COLOUR_GAIN = { white = 3.5, yellow = 3.5, green = 3.5, red = 3.5, blue = 2.5 }
M.AFL_GROUPS = { 'afl_white', 'afl_green', 'afl_red', 'afl_blue', 'afl_yellow' }
-- the other groups drawn at night only (trees.lua groupOff): the lamps' far glow, and the apron masts' pools of light
M.NIGHT_GROUPS = { 'lampglow', 'apron_glow' }
for colour, rgb in pairs(M.AFL_COLOURS) do
  for k, nits in ipairs(M.GLOW_NITS) do
    M.MATERIALS['bne_afl_' .. colour .. (k - 1)] = { rgb, nits * M.AFL_NITS_FACTOR * (M.AFL_COLOUR_GAIN[colour] or 1) }
  end
end

-- Late at night fewer windows are lit (the user, 2026-11-08: "have less lit windows depending on how late it is, peaking
-- at 5 am"): each window material's emissive map in three steps of the night (tools/build_night_windows.py,
-- build_sky_windows.py, build_french_houses.py: each window or room its own level and its own step to go dark, a later
-- step's map lighting a subset of the one before), swapped at the clock hours of M.LATE ({ hour, step }: the evening's
-- until 23:15, from then about two thirds of its windows, from 3:00 about a third (the skyline three fifths: it never
-- goes dark), the evening's again from 6:30). (S-moreo's PR #916 split each window sheet into three materials dimmed
-- by their factors at their own hours: the materials cost 9 % of the frame rate in Times Square at night, 2026-11-08;
-- one map per step keeps one material per sheet.)
local SHAPES = '/levels/beamng_earth/art/shapes/beamngEarth/'
local function steps(base, ext)
  return { SHAPES .. base .. ext, SHAPES .. base .. '_late' .. ext, SHAPES .. base .. '_dawn' .. ext }
end
M.MAPS = {
  bne_bld_facade = steps('bne_facade_night_e', '.dds'),
  bne_bld_office = steps('bne_office_night_e', '.dds'),
  bne_bld_shop = steps('bne_office_night_e', '.dds'),
  bne_bld_sky = steps('bne_sky_night_e', '.dds'),
  bne_bld_skywin = steps('bne_sky_night_e', '.dds'),
  bne_fr_house_glass_lit = steps('fr_houses/glass', '.emissive.dds'),
}
M.LATE = { { 23.25, 2 }, { 3, 3 }, { 6.5, 1 } }

-- The clock hour by the stock environment (0 .. 24; its time 0 is noon), nil without one.
function M.hour()
  local env = rawget(_G, 'core_environment')
  if type(env) ~= 'table' or type(env.getTimeOfDay) ~= 'function' then return nil end
  local ok, tod = pcall(env.getTimeOfDay)
  if not ok or type(tod) ~= 'table' or type(tod.time) ~= 'number' then return nil end
  return (tod.time * 24 + 12) % 24
end

-- Pure: the night's step (M.MAPS' index) at the clock hour (the evening's without one).
function M.step(hour)
  if not hour then return 1 end
  local function since(h) return (h - 12) % 24 end    -- (hours from noon: the night in one piece)
  local t = since(hour)
  local step, at, last, lastAt = nil, -1, 1, -1
  for _, e in ipairs(M.LATE) do
    local s = since(e[1])
    if s <= t and s > at then step, at = e[2], s end
    if s > lastAt then last, lastAt = e[2], s end
  end
  return step or last
end

-- The street lamps' light: a pool of LIGHTS_MAX spot lights (no shadows), every LIGHTS_S moved to the lamps nearest
-- the camera (their lenses: the road tiles' lamplens rows, furniture.py), pointing down: within AROUND_M all round, and
-- out to NEAR_M in front of the camera (within VIEW_COS of its heading; the user, 2026-10-27: "at night street lamps
-- only turn on when close to the camera", the pool had 40 within 180 m all round). A moved light costs nothing new: the
-- pool is made once (a few a frame) and only switched off by day. (After MihneaTeodorStoica's PR #340, which kept 24
-- point lights within 90 m.) Farther lamps show their glow (furniture.py G_GLOW, out to where the road tiles end).
M.LIGHTS_MAX = 128
-- the quality setting's lamp light counts (settings.lua 'nightLights')
M.QUALITY_LIGHTS = { few = 48, normal = 128, many = 256 }
function M.setLightCount(level)
  M.LIGHTS_MAX = M.QUALITY_LIGHTS[level] or M.QUALITY_LIGHTS.normal
end
M.LIGHTS_S = 0.25
M.NEAR_M = 900
M.AROUND_M = 60
M.VIEW_COS = 0.42           -- (65 degrees off the heading: a wide picture's side, and a little more)
M.MAKE_PER_STEP = 4
-- (sodium orange, as West Coast USA's night streets.) A real street lamp's light is not a disc under it (the user,
-- 2026-10-27: "see how wide the light from real street lights are"): the IES distributions road lamps use reach 1.75-2.75
-- mounting heights across the street (types II / III: ~16-25 m from a 9 m head), little behind the pole, and throw
-- their peak 2.25-3.75 heights along the road (medium): aimed tilt degrees toward the road (the lens row's yaw: the
-- lamp's arm), a soft edge (inner .. outer); before, a hard-edged 50 m disc centred under the head.
M.LIGHT = { range = 36, inner = 50, outer = 130, brightness = 8.0, color = '1 0.66 0.33 1', drop = 0.12, tilt = 12 }

-- A road mast's floodlight (furniture.py G_HIGH_MAST_LENS; the apron masts' is APRON_MAST, below): wide and even. At range 70 and brightness 12 it was
-- blinding white under the mast and died away within a few tens of metres, leaving focused blotches (the user, 2026-11-17:
-- "need to be larger but less intense ... much wider range would be ideal"): over twice the range, under half the
-- brightness, and a wider full-strength cone (inner 110: the pool under the head flat to about 26 m out, the edge soft to
-- 150 degrees, 67 m from an 18 m mast). The same light count: only each light's reach grew.
M.HIGH_MAST = { range = 160, inner = 110, outer = 150, brightness = 4.5, color = '1 0.82 0.60 1', drop = 0.12, tilt = 0 }
-- the mapped lamps' own colours (BNE_LAMP_TAGS: light:colour / lamp_type; server furniture.LENS_COLOURS): an LED's cool
-- white, a warm white / yellow; the stock profile otherwise
M.LIGHT_WHITE = { range = 36, inner = 50, outer = 130, brightness = 8.0, color = '0.86 0.92 1 1', drop = 0.12, tilt = 12 }
M.LIGHT_YELLOW = { range = 36, inner = 50, outer = 130, brightness = 8.0, color = '1 0.86 0.55 1', drop = 0.12, tilt = 12 }
local LENS_PROFILE = { lamplens_white = 'LIGHT_WHITE', lamplens_yellow = 'LIGHT_YELLOW' }
M.LANTERN = { range = 20, inner = 65, outer = 150, brightness = 4.0, color = '1 0.68 0.12 1', drop = 0.12, tilt = 0 }

-- An apron mast's floodlight (airsideprops.py G_LENS): a real apron is one even wash of white-orange light, every mast lit
-- (the user, 2026-11-17: ours were a few bright puddles with dark gaps, the far aprons dark). One spot per mast, made flat
-- the way a real mast's heads, aimed outward, make it: raised APRON_LIFT_M over the head (drop is negative: the light sits
-- 48 m up on an 18 m mast). The ground half way between two masts 90 m apart (45 m out) then gets about 0.4 of what is under
-- the mast (cosine of the angle over the distance squared), as 18 m up it got 0.05: a puddle under each, dark between. The
-- cone: full strength to 50 degrees off the vertical (57 m out), soft to 65 (103 m), past the next mast. Range 150, past
-- the cone's slant edge (113 m): no light volume the cone does not fill. Brightness 5, a little over the road masts' 4.5:
-- two or three pools overlap on an apron, so the middle of it is about as bright as under a mast.
M.APRON_LIFT_M = 30
M.APRON_MAST = { range = 150, inner = 100, outer = 130, brightness = 5.0, color = '1 0.88 0.66 1',
                 drop = -M.APRON_LIFT_M, tilt = 0 }
-- The pool's share for the apron masts (the quality setting's count of lights: LIGHTS_MAX): the nearest APRON_SHARE of it
-- at most, within APRON_NEAR_M ahead of the camera (APRON_AROUND_M all round), taken before the street lamps and the rest
-- of the lights, which have the others. (Before, a mast was one of the lenses by distance only: a mast 150 m off could lose its
-- light to the street lamps nearer, and the apron lit up one mast at a time.) Past the real lights' reach the flat
-- glow on the ground under each mast (apron_glow: tools/build_apron_glow.py, drawn from its NEAR_M out) lights the apron.
M.APRON_SHARE = 0.4
M.APRON_NEAR_M = 450
M.APRON_AROUND_M = 200

local brightnessScale, glowScale, beamScale = 1, 1, 1
local lampGlowEnabled
local aflEnabled            -- the airfield lights' groups shown (AFL_GROUPS: on at night)
local lastCheck = -1e9
local shown = {}         -- material name -> the factor and nits set (set again only when they change)
local shownMap = {}      -- material name -> the emissive map set (none: its materials.json's, M.MAPS' first)
local lastLights = -1e9
M.night = nil            -- the state applied (nil: none yet)
M.errors = 0
local lenses = {}        -- road tile key -> { {x, y, z}, ... }
-- other lights' places: name -> function returning { {x, y, z}, ... } (gasstations.lua: the pump islands under their canopy)
M.providers = {}
local pool = {}          -- { id, at (lens table or nil) }

-- Whether it is night by the stock environment (nil when there is no time of day, as in the main menu), or dark enough
-- by the weather before it (beamngEarth_weather.duskDark: a thick deck in rain widens the night window by up to 1.5 h,
-- as street lamps' photocells switch on under a storm's sky; the weather plan's 4.11).
function M.isNight()
  local env = rawget(_G, 'core_environment')
  if type(env) ~= 'table' or type(env.getLightState) ~= 'function' then return nil end
  local ok, st = pcall(env.getLightState)
  if not ok or type(st) ~= 'table' then return nil end
  if st.isNight == true then return true end
  local w = rawget(_G, 'beamngEarth_weather')
  if w and w.duskDark then
    local okd, dark = pcall(w.duskDark, st)
    if okd and dark then return true end
  end
  return false
end

-- Day / night and the night's step onto the materials, each set (and reloaded) only when its glow or map changes. (By
-- day a map stays: the glow is off, and the evening's comes back at dusk with the glow.)
local function apply(night, step)
  for name, glow in pairs(M.MATERIALS) do
    local nits = glow.streetLamp and glow[2] * glowScale or glow[2]
    local want = night and (glow[1] .. '|' .. nits) or 'off'
    local maps = M.MAPS[name]
    local map = night and maps and maps[step] or nil
    if map == (shownMap[name] or (maps and maps[1])) then map = nil end
    if shown[name] ~= want or map then
      local m = scenetree.findObject(name)
      if m then
        local ok = pcall(function()
          if map then m:setField('emissiveMap', 0, map) end
          m:setField('emissiveFactor', 0, night and nits > 0 and glow[1] or '0 0 0')
          m:setField('emissiveIntensityNits', 0, tostring(night and nits or -1))
          m:flush()
          m:reload()
        end)
        if ok then
          shown[name] = want
          if map then shownMap[name] = map end
        else
          M.errors = M.errors + 1
        end
      end
    end
  end
  -- the lamps' far glow and the apron pools' (NIGHT_GROUPS: trees.lua's lampglow and apron_glow groups, off by day and
  -- with the glow setting at 0), the airfield lights' (AFL_GROUPS: on at night)
  local showLampGlow = night and glowScale > 0
  local aflOn = night and true or false
  if showLampGlow ~= lampGlowEnabled or aflOn ~= aflEnabled then
    -- (one setGroupEnabled call per state: at dusk and dawn, one refresh for all of them)
    local okt, trees = pcall(require, 'beamngEarth/trees')
    if okt and trees.setGroupEnabled then
      local byState = {}
      local function add(groups, on)
        byState[on] = byState[on] or {}
        for _, g in ipairs(groups) do table.insert(byState[on], g) end
      end
      if showLampGlow ~= lampGlowEnabled then add(M.NIGHT_GROUPS, showLampGlow) end
      if aflOn ~= aflEnabled then add(M.AFL_GROUPS, aflOn) end
      local ok = true
      for _, on in ipairs({ true, false }) do
        if byState[on] then ok = pcall(trees.setGroupEnabled, byState[on], on) and ok end
      end
      if ok then lampGlowEnabled, aflEnabled = showLampGlow, aflOn end
    end
  end
  M.night = night
  M.nightStep = night and step or nil
end

-- A road tile's furniture rows (roads.lua: { group index, x, y, z, yaw, ... } with its groups): its lenses.
function M.onRows(key, items, groups)
  local groupsById = {}
  for i, g in ipairs(type(groups) == 'table' and groups or {}) do
    if g == 'lamplens' or g == 'high_mast_light' or g == 'fr_lantern_light' or g == 'apron_mast_light' or LENS_PROFILE[g] then
      groupsById[i - 1] = g
    end
  end
  if type(items) ~= 'table' then lenses[key] = nil; return end
  local out = {}
  for _, r in ipairs(items) do
    if type(r) == 'table' and groupsById[r[1]] and r[2] and r[3] and r[4] then
      local g = groupsById[r[1]]
      -- (x, y, z, yaw, a lantern's, a road high mast's, a mapped lamp's own profile, an apron mast's; the apron masts are
      -- not street lamps: the street lights' brightness and beam settings leave them)
      out[#out + 1] = { r[2], r[3], r[4], r[5], g == 'fr_lantern_light', g == 'high_mast_light', LENS_PROFILE[g],
                        g == 'apron_mast_light', streetLamp = g ~= 'apron_mast_light' }
    end
  end
  lenses[key] = #out > 0 and out or nil
end

function M.dropKey(key) lenses[key] = nil end

-- Origin rebase (core.lua finishRebase): p_new = R*p + t.
function M.transform(xf)
  for _, list in pairs(lenses) do
    for _, l in ipairs(list) do l[1], l[2], l[3] = xf:apply(l[1], l[2], l[3]) end
  end
  for _, e in ipairs(pool) do e.at = nil end           -- (placed again at the next step)
end

-- Pure: the n nearest lenses (and providers' places) to (x, y) within r (their tables, nearest first). With a heading
-- (fx, fy) (unit): those within `around` all round, the others only within VIEW_COS of it. kind: 'apron' only the apron
-- masts', 'other' all but those (and the providers' places), nil all.
function M.nearest(x, y, r, n, fx, fy, around, kind)
  local cand, r2 = {}, r * r
  local limit = math.max(0, math.floor(n))
  if limit == 0 then return cand end
  local a2 = (around or r) ^ 2
  local function consider(l)
    if kind and (kind == 'apron') ~= (l[8] == true) then return end
    local dx, dy = l[1] - x, l[2] - y
    local d = dx * dx + dy * dy
    if d <= r2 and (d <= a2 or not fx or dx * fx + dy * fy >= M.VIEW_COS * math.sqrt(d)) then
      -- Retain only the pool's nearest lights in a max heap. Distant lenses
      -- need no candidate allocation, and only pool-sized arrays are sorted.
      local count = #cand
      if count < limit then
        local i, entry = count + 1, { l, d }
        while i > 1 do
          local parent = math.floor(i / 2)
          if cand[parent][2] >= d then break end
          cand[i] = cand[parent]; i = parent
        end
        cand[i] = entry
      elseif d < cand[1][2] then
        local i, entry = 1, cand[1]
        entry[1], entry[2] = l, d
        while i * 2 <= count do
          local child = i * 2
          if child < count and cand[child + 1][2] > cand[child][2] then child = child + 1 end
          if cand[child][2] <= d then break end
          cand[i] = cand[child]; i = child
        end
        cand[i] = entry
      end
    end
  end
  for _, list in pairs(lenses) do
    for _, l in ipairs(list) do consider(l) end
  end
  if kind ~= 'apron' then
    for _, fn in pairs(M.providers) do
      local ok, pts = pcall(fn)
      if ok and type(pts) == 'table' then for _, l in ipairs(pts) do consider(l) end end
    end
  end
  table.sort(cand, function(a, b) return a[2] < b[2] end)
  local out = {}
  for i = 1, math.min(n, #cand) do out[i] = cand[i][1] end
  return out
end

local function newLight()
  local o = createObject('SpotLight')
  if not o then return nil end
  local L = M.LIGHT
  o:setField('range', 0, tostring(L.range))
  o:setField('innerAngle', 0, tostring(L.inner))
  o:setField('outerAngle', 0, tostring(L.outer))
  o:setField('brightness', 0, tostring(L.brightness))
  o:setField('color', 0, L.color)
  o:setField('castShadows', 0, 'false')
  o:setField('isEnabled', 0, 'false')
  o.canSave = false
  o:registerObject('')
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(o) end
  return o:getID()
end

local function applyProfile(e, l, o)
  local L = l[8] and M.APRON_MAST or l[6] and M.HIGH_MAST or l[5] and M.LANTERN or (l[7] and M[l[7]]) or M.LIGHT
  local intensity = L.brightness * (l.streetLamp and brightnessScale or 1)
  local beam = l.streetLamp and beamScale or 1
  if e.profile ~= L or e.intensity ~= intensity or e.beam ~= beam then
    for field, value in pairs({ range = L.range, innerAngle = L.inner * beam, outerAngle = math.min(175, L.outer * beam),
                                brightness = intensity, color = L.color }) do
      o:setField(field, 0, tostring(value))
    end
    e.profile, e.intensity, e.beam = L, intensity, beam
  end
  return L
end

local function refreshStreetLights()
  for _, e in ipairs(pool) do
    if e.at and e.at.streetLamp then
      local o = scenetree.findObjectById(e.id)
      if o then applyProfile(e, e.at, o) end
    end
  end
end

function M.setBrightness(percent)
  brightnessScale = percent / 100
  refreshStreetLights()
end

function M.setBeam(percent)
  beamScale = percent / 100
  refreshStreetLights()
end

function M.setGlow(percent)
  glowScale = percent / 100
  lastCheck = -1e9
end

local function place(e, l)
  local o = scenetree.findObjectById(e.id)
  if not o then return end
  if l then
    local L = applyProfile(e, l, o)
    if l[4] then                                        -- (its forward, local y: down, tilted toward the road)
      local a, t = math.rad(l[4]), math.rad(L.tilt)
      local c, s = math.cos(a), math.sin(a)
      local q = quatFromDir(vec3(c * math.sin(t), s * math.sin(t), -math.cos(t)), vec3(c, s, 0))
      o:setPosRot(l[1], l[2], l[3] - L.drop, q.x, q.y, q.z, q.w)
    else
      local m = MatrixF(true)
      m:setFromEuler(vec3(math.pi / 2, 0, 0))           -- (straight down: -pi/2 pointed it up)
      m:setPosition(vec3(l[1], l[2], l[3] - L.drop))
      o:setTransform(m)
    end
  end
  if (l ~= nil) ~= (e.at ~= nil) then o:setField('isEnabled', 0, l and 'true' or 'false') end
  e.at = l
end

local function stepLights(night)
  if not night then
    for _, e in ipairs(pool) do if e.at then place(e, nil) end end
    return
  end
  local cx, cy, fx, fy = 0, 0, nil, nil
  local ok, p = pcall(core_camera.getPosition)
  if ok and p then cx, cy = p.x, p.y end
  local okf, f = pcall(core_camera.getForward)
  if okf and f then
    local h = math.sqrt(f.x * f.x + f.y * f.y)
    if h > 0.3 then fx, fy = f.x / h, f.y / h end     -- (looking nearly straight down: all round)
  end
  -- the apron masts first (their share of the pool), the street lamps and the rest the others' places
  local want = M.nearest(cx, cy, M.APRON_NEAR_M, math.floor(M.LIGHTS_MAX * M.APRON_SHARE), fx, fy, M.APRON_AROUND_M, 'apron')
  local rest = M.nearest(cx, cy, M.NEAR_M, M.LIGHTS_MAX - #want, fx, fy, M.AROUND_M, 'other')
  for _, l in ipairs(rest) do want[#want + 1] = l end
  local made = 0
  while #pool < #want and made < M.MAKE_PER_STEP do
    local id = newLight()
    if not id then M.errors = M.errors + 1; break end
    pool[#pool + 1] = { id = id }
    made = made + 1
  end
  -- the lights already on a wanted lens stay; the others take the rest
  local keep, free = {}, {}
  local wanted = {}
  for _, l in ipairs(want) do wanted[l] = true end
  for _, e in ipairs(pool) do
    if e.at and wanted[e.at] then keep[e.at] = true else free[#free + 1] = e end
  end
  for _, l in ipairs(want) do
    if not keep[l] then
      local e = table.remove(free)
      if not e then break end
      place(e, l)
    end
  end
  for _, e in ipairs(free) do if e.at then place(e, nil) end end
end

-- Every frame (core.lua; cheap: day / night and the night's step looked at every CHECK_S, a material set only when its
-- glow or map changes, or when it is first found (a material file loaded after a check); the lights every LIGHTS_S).
function M.update()
  local now = os.clockhp()
  if now - lastCheck >= M.CHECK_S then
    lastCheck = now
    local night = M.isNight()
    if night ~= nil then apply(night, night and M.step(M.hour()) or nil) end
  end
  if now - lastLights >= M.LIGHTS_S and (M.night or #pool > 0) then
    lastLights = now
    local ok = pcall(stepLights, M.night == true)
    if not ok then M.errors = M.errors + 1 end
  end
end

-- A new level or session: the materials are new (applied again at the next check), the lights gone.
function M.reset()
  lampGlowEnabled = nil
  aflEnabled = nil
  M.night, M.nightStep, lastCheck, lastLights, shown, shownMap = nil, nil, -1e9, -1e9, {}, {}
  for _, e in ipairs(pool) do
    local o = scenetree.findObjectById(e.id)
    if o then o:delete() end
  end
  pool, lenses = {}, {}
end

function M.status()
  local on, n = 0, 0
  for _, e in ipairs(pool) do if e.at then on = on + 1 end end
  for _, list in pairs(lenses) do n = n + #list end
  return { night = M.night, step = M.nightStep, errors = M.errors, lights = #pool, lit = on, lenses = n }
end

return M
