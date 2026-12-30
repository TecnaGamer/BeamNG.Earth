-- Winter road details (wintergrip.lua): a cleared road's asphalt while Earth shows a stand-in photo.
-- Earth draws the road as the terrain block's asphalt layer in the colours of the block's ground photo. Its full photo
-- has the cleared roads grey; the stand-in it shows until that one is painted (hm_..._base_q.jpg, made of the far
-- tiles' pictures) has most of them under the ground's snow. At speed the full one never comes in time (in game
-- 2026-12-27, M-12 at 160-200 km/h: 1 full photo for 48 blocks): the road turned white a block on. Here the asphalt
-- layer takes a plain asphalt colour (ours, art/beamngEarth/wintergrip/asphalt_<px>.png) while such a photo is on and the
-- road under the player is clear of snow. Every new photo sets all layers again, so a full one puts the road back.
-- The colour is set inside Earth's own block swap, just before it hands the block to the engine: set after it, the
-- engine would make its texture arrays a second time.
local M = {}

M.LAYER = 'bngEarthGroundAsphalt'
M.STAND_IN = '_base_q%.%w+$'
M.TEX = '/art/beamngEarth/wintergrip/asphalt_%d.png'
M.SIZES = { [1024] = true, [2048] = true, [4096] = true }    -- (the ground photo's: a layer's base must be of its size)
M.CLEAR = { clear = true, frost = true }                     -- the road's category (patches.category) with no snow on it
M.used, M.failed = 0, 0

local wanted = false            -- the road under the player is clear and the land snowy
local hooked = nil              -- { t = Earth's terrain module, swap, setBase = its own, mySwap, mySetBase = ours }

-- Pure: the colour map for a block photo `base` at `px` pixels, or nil (the photo's own).
function M.mapFor(base, px, want)
  if not want or type(base) ~= 'string' or not base:find(M.STAND_IN) or not M.SIZES[tonumber(px) or 0] then return nil end
  return string.format(M.TEX, px)
end

local function paint(t, base)
  local tex = M.mapFor(base, t.BASE_TEX_SIZE, wanted)
  if not tex then return false end
  local m = scenetree.findObject(M.LAYER)
  if not m then return false end
  m:setField('baseColorBaseTex', 0, tex)
  M.used = M.used + 1
  return true
end

local function terrain() return package.loaded['beamngEarth/terrain'] end

-- want: see wanted. Called every tick; Earth's functions are wrapped once (again after a level or code reload).
function M.set(want)
  wanted = want and true or false
  local t = terrain()
  if not t or type(t.swap) ~= 'function' or type(t.setBase) ~= 'function' then return end
  if hooked and hooked.t == t and t.swap == hooked.mySwap then return end
  if not wanted then return end
  local h = { t = t, swap = t.swap, setBase = t.setBase }
  -- (Earth's swap reads maxHeight once, tostring(maxHeight), after it set the layers' photo and before the block's file)
  h.mySwap = function(ter, square, maxHeight, x, y, z, layers, base, baseSize, ...)
    if not wanted or M.failed > 0 or not M.mapFor(base, t.BASE_TEX_SIZE, wanted) then
      return h.swap(ter, square, maxHeight, x, y, z, layers, base, baseSize, ...)
    end
    local read = false
    local height = setmetatable({}, { __tostring = function()
      if not read then read = true; pcall(paint, t, base) end
      return tostring(maxHeight)
    end })
    local ok, done = pcall(h.swap, ter, square, height, x, y, z, layers, base, baseSize, ...)
    if ok and done then
      if not read then M.failed = M.failed + 1 end      -- (another Earth, whose swap never asks: no use here)
      return done
    end
    -- refused or failed: once more with the plain number; if that one works, ours was in the way: never again
    local again = h.swap(ter, square, maxHeight, x, y, z, layers, base, baseSize, ...)
    if again then M.failed = M.failed + 1 end
    return again
  end
  h.mySetBase = function(path, size, ...)
    local r = h.setBase(path, size, ...)
    if r and paint(t, path) then
      pcall(function()
        for i, name in ipairs(t.slots or {}) do
          if name == M.LAYER then t.get():updateMaterial(i - 1, name) end
        end
      end)
    end
    return r
  end
  t.swap, t.setBase = h.mySwap, h.mySetBase
  hooked = h
end

-- Earth's own functions back (the colour goes with the next block).
function M.restore()
  wanted = false
  if hooked then
    if hooked.t.swap == hooked.mySwap then hooked.t.swap = hooked.swap end
    if hooked.t.setBase == hooked.mySetBase then hooked.t.setBase = hooked.setBase end
  end
  hooked = nil
end

function M.active() return hooked ~= nil end

return M
