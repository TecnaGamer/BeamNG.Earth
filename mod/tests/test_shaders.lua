-- luajit mod/tests/test_shaders.lua
-- The mod's own shaders (mod/beamng_earth/shaders) and every shader file named in a ShaderData of ours, read as the
-- compiler reads them: what a file calls or includes must be defined by then. #1597: precip.h.hlsl of the game uses
-- uniform_sampler2D and leaves it to whoever includes it to include shaders/common/hlsl.h first; our drop shader did
-- not, so it never compiled, and the game quietly drew the drops without it. Then the two things that compile and still
-- draw nothing or garbage (seen in the game, Vulkan): a position handed on as POSITION, and a vertex without its colour.
-- The game's files are not in the repo: GAME says what each one we use defines and needs. With the game installed (or
-- BNGE_GAME_DIR) the table is checked against the real files too.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local check = T.check
local MOD = dir .. '/../beamng_earth/'

-- the game's files: names they define for others, names they need defined before them, files they include
local GAME = {
  ['shaders/common/hlsl.h'] = { defines = { 'uniform_sampler2D', 'tex2D', 'tex2Dlod' }, needs = {} },
  ['shaders/common/precip.h.hlsl'] = { defines = { 'Conn', 'diffuseMap', 'modelview', 'fadeStartEnd', 'cameraPos', 'ambient' },
    needs = { 'uniform_sampler2D' } },
  ['shaders/common/precipP.hlsl'] = { defines = {}, needs = { 'uniform_sampler2D', 'tex2D' } },
  ['shaders/common/precipV.hlsl'] = { defines = {}, needs = { 'uniform_sampler2D' } },
}
local function set(s) local t = {}; for w in s:gmatch('%S+') do t[w] = true end; return t end
-- the language itself (the calls used so far; a new one is added here on purpose)
local HLSL = set('if for while switch return register float float2 float3 float4 int uint bool half float3x3 float4x4 ' ..
  'mul length distance normalize dot cross abs clamp saturate min max lerp smoothstep step pow exp log log2 sqrt rsqrt ' ..
  'floor ceil frac fmod sign sin cos tan atan2 any all ddx ddy fwidth clip defined')
-- the texture and constants the game fills in by name: they must be declared (uniform ...) before they are used
local SHARED = set('diffuseMap modelview fadeStartEnd cameraPos ambient')

local function read(path)
  local f = io.open(path, 'rb'); if not f then return nil end
  local s = f:read('*a'); f:close(); return (s:gsub('\r', ''))
end
local function strip(s) return (s:gsub('/%*.-%*/', ' '):gsub('//[^\n]*', '')) end

-- One shader from its first line on -> the problems found. files: path -> text of the mod's own files.
local function compile(path, files)
  local known, bad, depth = {}, {}, 0
  local function say(p, what) bad[#bad + 1] = p .. ': ' .. what end
  local function walk(p)
    local text = files[p]
    local g = GAME[p]
    if not text and g then
      for _, n in ipairs(g.needs) do if not known[n] then say(p, n .. ' is not defined when it is included') end end
      for _, n in ipairs(g.defines) do known[n] = true end
      return
    end
    if not text then return say(p, 'no such file in the mod, and not in this test\'s table of the game\'s files') end
    depth = depth + 1
    if depth > 8 then return say(p, 'includes itself') end
    -- (a branch not taken is read too: a name missing there is missing in the variant that takes it)
    for line in (strip(text) .. '\n'):gmatch('([^\n]*)\n') do
      local inc = line:match('^%s*#%s*include%s*["<]([^">]+)[">]')
      local def, rest = line:match('^%s*#%s*define%s+([%w_]+)(.*)$')
      if inc then
        if not inc:match('^shaders/') then say(p, inc .. ': name it from shaders/ on, as the game\'s own files do') end
        walk(inc)
      else
        if def then known[def] = true; line = rest elseif line:match('^%s*#') then line = '' end
        local ret, fn = line:match('^%s*([%w_]+)%s+([%a_][%w_]*)%s*%(')     -- a function made here
        if fn and ret ~= 'return' and ret ~= 'else' then known[fn] = true end
        for w in line:gmatch('([%a_][%w_]*)%s*%(') do
          if not known[w] and not HLSL[w] then say(p, w .. '() is not defined: include the file that defines it') end
        end
        local own = line:match('^%s*uniform%s+[%w_]+%s+([%w_]+)') or line:match('^%s*uniform_sampler2D%(([%w_]+)')
        if own then known[own] = true end
        for w in line:gmatch('[%a_][%w_]*') do
          if SHARED[w] and not known[w] then say(p, w .. ' is not declared') end
        end
      end
    end
    depth = depth - 1
  end
  walk(path)
  -- what the vertex shader takes and hands on (the game's precipitation vertex: position, colour, texture coordinate)
  local all = {}
  local function gather(p)
    local text = strip(files[p] or '')
    for inc in text:gmatch('#%s*include%s*"([^"]+)"') do if #all < 20 then gather(inc) end end
    all[#all + 1] = text
  end
  gather(path)
  local s = table.concat(all, '\n')
  local out, inn = s:match('([%w_]+)%s+main%s*%(%s*([%w_]+)')
  if out and not out:match('^float') then
    local o = s:match('struct%s+' .. out .. '%s*(%b{})') or ''
    if not o:find('SV_Position', 1, true) then say(path, out .. ' hands no SV_Position on: nothing is drawn') end
    local order = {}
    for sem in (s:match('struct%s+' .. inn .. '%s*(%b{})') or ''):gmatch(':%s*([%w_]+)') do order[#order + 1] = sem end
    if table.concat(order, ' ') ~= 'POSITION COLOR TEXCOORD0' then
      say(path, inn .. ' is not the engine\'s vertex, POSITION COLOR TEXCOORD0: ' .. table.concat(order, ' '))
    end
  end
  return bad
end

-- the mod's shaders, and what its Lua names in a ShaderData
local files, named = {}, {}
local function find(cmd) local h = assert(io.popen(cmd)); local s = h:read('*a'); h:close(); return s end
local win = package.config:sub(1, 1) == '\\'
local function under(d, ext)
  local out = {}
  local root = MOD .. d
  local s = win and find('dir /s /b "' .. root:gsub('/', '\\') .. '\\*' .. ext .. '"') or find('find "' .. root .. '" -name "*' .. ext .. '"')
  for p in s:gmatch('[^\r\n]+') do out[#out + 1] = (p:gsub('\\', '/')) end
  table.sort(out); return out
end
for _, p in ipairs(under('shaders', '.hlsl')) do files['shaders/' .. p:match('.*/shaders/(.*)$')] = read(p) end
for _, p in ipairs(under('lua', '.lua')) do
  local s = read(p)
  if s:find('ShaderData', 1, true) then
    for f in s:gmatch('[\'"]/?(shaders/[%w_/%.]+%.hlsl)[\'"]') do named[f] = p:match('[^/]+$') end
  end
end
local n = 0
for f, by in pairs(named) do
  n = n + 1
  local bad = compile(f, files)
  check(#bad == 0, f .. ' (named in ' .. by .. ') would not compile: ' .. table.concat(bad, '; '))
end
check(n >= 3, 'the drop shaders are found in the Lua: ' .. n)
for f in pairs(files) do
  local bad = compile(f, files)
  check(#bad == 0, f .. ' would not compile: ' .. table.concat(bad, '; '))
  check(named[f] ~= nil or f:match('%.h%.hlsl$'), f .. ' is named in a ShaderData, or a header')
end

-- the check itself: what #1597 shipped first, and what the first tries in the game drew nothing or garbage with
local HEAD, NEAR = 'shaders/beamngEarth/precip.h.hlsl', 'shaders/beamngEarth/precipNearV.hlsl'
local function with(file, from, to)
  local t = {}
  for k, v in pairs(files) do t[k] = v end
  local a, b = t[file]:find(from, 1, true)
  assert(a, 'not in ' .. file .. ': ' .. from)
  t[file] = t[file]:sub(1, a - 1) .. to .. t[file]:sub(b + 1)
  return #compile(NEAR, t)
end
check(with(HEAD, '#include "shaders/common/hlsl.h"', '') == 1, 'without hlsl.h: found')
check(with(NEAR, HEAD, 'shaders/common/precip.h.hlsl') == 2, 'the game\'s own header, no macro and no SV_Position: found')
check(with(HEAD, 'position : SV_Position', 'position : POSITION') == 1, 'a POSITION handed on: found')
check(with(NEAR, 'float4 unset    : COLOR;', '') == 1, 'a vertex without its colour: found')
check(#compile('shaders/common/precipP.hlsl', files) == 2, 'the stock pixel shader alone: found')
check(#compile('x.hlsl', { ['x.hlsl'] = 'float4 main() : SV_Target { return noise9(1); }' }) == 1, 'an unknown call: found')
check(#compile('x.hlsl', { ['x.hlsl'] = '#include "shaders/common/other.hlsl"\n' }) == 1, 'an unknown file: found')

-- the table against the game's own files, where there is a game
local home = os.getenv('HOME') or ''
for _, g in ipairs({ os.getenv('BNGE_GAME_DIR') or '', home .. '/.local/share/Steam/steamapps/common/BeamNG.drive' }) do
  if g ~= '' and read(g .. '/shaders/common/hlsl.h') then
    for p, e in pairs(GAME) do
      local s = read(g .. '/' .. p)
      check(s ~= nil, 'the game has ' .. p)
      s = strip(s or '')
      for _, d in ipairs(e.defines) do check(s:find('%f[%w_]' .. d .. '%f[^%w_]') ~= nil, p .. ' has ' .. d) end
      for _, d in ipairs(e.needs) do
        check(not s:find('#define%s+' .. d .. '%f[^%w_]'), p .. ' still leaves ' .. d .. ' to others')
      end
    end
    print('checked against ' .. g)
    break
  end
end
T.done('shaders')
