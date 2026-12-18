-- One session sweep of the VFS tree-copy cache and its baked imposter mirror.
local M = {}

-- Historical layouts. A v1 latch wrote unsuffixed copies, the v1 leaf cycle and v2 wrote kind and step.
local layouts = { bare_v1 = 'twigs.materials.json', bare_v2 = 'twigs.materials.json',
  tint_v1 = 'tints.materials.json', tint_v2 = 'tints.materials.json' }
local function copyLayout(name)
  if type(name) ~= 'string' then return end
  local version, hash, build = name:match('^([a-z]+_v%d+)_([0-9a-f]+)_([%w.]+)$')
  if not layouts[version] or #hash ~= 8 then return end
  if build == 'x' or build:match('^%d+$') or build:match('^%d+%.%d+%.%d+%.%d+$') then return version end
end

-- The stock shapes used by these layouts (trees.lua). Keep the historical list closed to new shapes.
local shapes = {}
for name in ([[
  tree_aspen_bush_a tree_aspen_forest_b tree_aspen_small_a tree_aspen_small_c
  tree_beech_bush_b tree_beech_bush_c tree_beech_forest_a tree_beech_forest_group tree_beech_large_b
  tree_beech_large_c tree_beech_small_c tree_oak_bush_b tree_oak_bush_c tree_oak_forest_a tree_oak_forest_b
  tree_oak_forest_group tree_oak_large_a tree_oak_large_b tree_oak_large_c tree_oak_sml_a tree_oak_sml_b
  s_poplar_large_01 s_poplar_large_02
]]):gmatch('%S+') do shapes[name] = true end

local function copyFileName(name, layout, mirror)
  if type(name) ~= 'string' then return false end
  if mirror then
    name = name:match('^(.*)%.imposter%.dds$') or name:match('^(.*)%.imposter_normals%.dds$')
  end
  local stem = name and name:match('^(.*)%.cdae$')
  if not stem then return false end
  if layout == 'bare_v1' or layout == 'bare_v2' then return shapes[stem] end
  local tinted = stem:match('^(.*)_[fsw][1-4]$')
  stem = tinted or (layout == 'tint_v1' and stem)
  return stem and shapes[stem] and not stem:match('^s_poplar_')
end

-- A failed call unwinds the sweep coroutine. Only its season-check caller resumes it.
local function call(method, ...)
  local ok, result = pcall(FS[method], FS, ...)
  if not ok then error(result) end
  return result
end

local function exists(method, path)
  local result = call(method, path)
  assert(type(result) == 'boolean', 'invalid VFS existence result')
  return result
end

local function list(dir, includeDirs)
  local entries = call('findFiles', dir, '*', 0, true, includeDirs)
  assert(type(entries) == 'table', 'invalid VFS directory listing')
  return entries
end

-- BeamNG can return the mount prefix in lowercase. Preserve the exact spelling of the child.
local function childName(dir, path)
  if type(path) ~= 'string' or #path > #dir + 256 then return end
  local prefix = path:sub(1, #dir)
  if prefix ~= dir and prefix ~= dir:lower() then return end
  return path:sub(#dir + 1)
end

local function removeFile(dir, name)
  local result = call('removeFile', dir .. name)
  assert(result == 0 or result == true, 'VFS file removal failed')
end

local function sweepFolder(dir, layout, mirror, limit)
  local marker = not mirror and layouts[layout]
  local removed = 0
  while true do
    coroutine.yield() -- Fresh evidence for each batch, including the final empty-directory check.
    if not exists('directoryExists', dir) then return removed end
    local entries = list(dir, true)
    if next(entries) == nil then
      if removed > 0 then
        local result = call('directoryRemove', dir)
        assert(result == nil or result == 0 or result == true, 'VFS directory removal failed')
        assert(not exists('directoryExists', dir), 'VFS directory still exists')
      end
      return removed
    end

    -- Even the largest historical folder has at most 21 tinted shapes x 13 variants x 2 DDS files.
    -- findFiles returns a whole level. Bound the Lua work even if the VFS returns a much larger one.
    if #entries > 21 * 13 * 2 then return removed end
    -- A subdirectory can have a valid copy's name. Every entry must occur in the files-only listing.
    local files = list(dir, false)
    if #files ~= #entries then return removed end
    local isFile = {}
    for _, path in ipairs(files) do isFile[path] = true end
    local batch, sawMarker = {}, false
    for _, path in ipairs(entries) do
      if not isFile[path] then return removed end
      local name = childName(dir, path)
      if marker and name == marker then
        sawMarker = true
      elseif not copyFileName(name, layout, mirror) then
        return removed
      elseif #batch < limit then
        batch[#batch + 1] = name
      end
    end
    if marker then
      if not sawMarker or not exists('fileExists', dir .. marker) then return removed end
      if #batch < limit then batch[#batch + 1] = marker end -- Retain ownership evidence through earlier batches.
    end
    for _, name in ipairs(batch) do removeFile(dir, name) end
    removed = removed + #batch
  end
end

function M.sweep(shapesDir, bare, tint, limit)
  local removed = 0
  for _, base in ipairs({ shapesDir, '/temp' .. shapesDir }) do
    if exists('directoryExists', base) then
      local folders = list(base, true)
      -- Do not retain an arbitrarily large VFS result across checks.
      if #folders <= 4096 then
        for i, path in ipairs(folders) do
          if (i - 1) % limit == 0 then coroutine.yield() end
          local name = childName(base, path)
          if name then name = name:gsub('/$', '') end
          local layout = copyLayout(name)
          if layout and name ~= bare and name ~= tint and (layout ~= 'tint_v2' or tint) then
            removed = removed + sweepFolder(base .. name .. '/', layout, base ~= shapesDir, limit)
          end
        end
      end
    end
    coroutine.yield()
  end
  return removed
end

return M
