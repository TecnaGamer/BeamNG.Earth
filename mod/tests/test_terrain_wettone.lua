-- luajit mod/tests/test_terrain_wettone.lua  (tq340, 2026-12-05: the wet look must darken the paved terrain layers
-- without tinting them). The game's terrain shader (shaders/common/terrain/terrain.h.hlsl, calculateValue's colour
-- branch) is additive: value = saturate(base + (macro * 2 - 1) * macroStrength), base the photo (BC7 sRGB, decoded to
-- linear), macro the raw UNORM value (the wet look's black map: 0). A large strength clips the low channels first: at 0.3
-- a pale concrete tone went green and asphalt black (players' green, yellow and red wet roads). This runs that formula
-- on painted road tones (server/surface.py PHOTO_ROAD_*: paved flat (95,95,94); a tone mixed 0.75 over it) with each
-- wet step's near (largest) strength. The detail map's offset is left out (the stock asphalt detail is neutral grey).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local terrain = require('beamngEarth/terrain')

local function lin(c)
  c = c / 255
  if c <= 0.04045 then return c / 12.92 end
  return ((c + 0.055) / 1.055) ^ 2.4
end
local function srgb(l)
  l = math.max(0, math.min(1, l))
  local v = l <= 0.0031308 and l * 12.92 or 1.055 * l ^ (1 / 2.4) - 0.055
  return v * 255
end
-- The shader's colour with a macro map of raw value m at strength s, back in sRGB 0..255; and whether a channel clipped.
local function shade(c, m, s)
  local out, clipped = {}, false
  for i = 1, 3 do
    local v = lin(c[i]) + (m * 2 - 1) * s
    if v <= 0 then clipped = true end
    out[i] = srgb(v)
  end
  return out, clipped
end
local function chroma(c) return math.max(c[1], c[2], c[3]) - math.min(c[1], c[2], c[3]) end
local function luma(c) return 0.299 * c[1] + 0.587 * c[2] + 0.114 * c[3] end

-- (the formula against tq340's numbers: the old wet step on pale concrete)
local old = shade({ 168, 178, 160 }, 0, 0.3)
T.check(math.abs(old[1] - 85.3) < 0.5 and math.abs(old[2] - 106.4) < 0.5 and math.abs(old[3] - 64.2) < 0.5,
  string.format('the formula: 0.3 took (168,178,160) to (85,106,64), got (%.1f,%.1f,%.1f)', old[1], old[2], old[3]))

local ROADS = {
  { 'pale concrete', { 168, 178, 160 } },
  { 'mid paved', { 111, 120, 106 } },
  { 'dark paved flat', { 95, 95, 94 } },
  { 'darkest paved tone', { 65, 67, 61 } },
}
local MAX_CHROMA_GROWTH = 3.0          -- sRGB units: no visible tint
local MIN_DARKER = { [1] = 2.0, [2] = 4.0 }   -- sRGB luma units, damp / wet, on every road

local function stepFields(step)
  local f = {}
  for _, e in ipairs(terrain.WET_FIELDS[step] or {}) do
    if e.layers == nil or ('bngEarthGroundAsphalt'):find(e.layers) then f[e[1]] = e[2] end
  end
  return f
end

local darker = {}
for step = 1, 2 do
  local f = stepFields(step)
  T.check(f.baseColorMacroTex == terrain.WET_BLACK, 'step ' .. step .. ': the macro colour map is the black map')
  local s = tonumber(tostring(f.baseColorMacroStrength or ''):match('^%s*(%S+)'))
  local far = tonumber(tostring(f.baseColorMacroStrength or ''):match('^%s*%S+%s+(%S+)'))
  T.check(s ~= nil and far ~= nil and far <= s, 'step ' .. step .. ': near and far strengths, the far no larger')
  s = s or 1
  darker[step] = {}
  for _, r in ipairs(ROADS) do
    local name, dry = r[1], r[2]
    local wet, clipped = shade(dry, 0, s)
    local tag = string.format('step %d at %g, %s (%d,%d,%d) -> (%.1f,%.1f,%.1f)', step, s, name, dry[1], dry[2], dry[3],
      wet[1], wet[2], wet[3])
    T.check(not clipped, tag .. ': no channel clipped to black')
    local grow = chroma(wet) - chroma(dry)
    T.check(grow <= MAX_CHROMA_GROWTH, string.format('%s: max-min grew %.1f (max %.1f)', tag, grow, MAX_CHROMA_GROWTH))
    local d = luma(dry) - luma(wet)
    darker[step][name] = d
    T.check(d >= MIN_DARKER[step], string.format('%s: darker by %.1f luma (at least %.1f)', tag, d, MIN_DARKER[step]))
  end
end
for _, r in ipairs(ROADS) do
  T.check(darker[1][r[1]] < darker[2][r[1]], r[1] .. ': damp darkens less than wet')
end

T.done('test_terrain_wettone')
