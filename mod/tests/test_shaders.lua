-- luajit mod/tests/test_shaders.lua
-- The mod's own shaders (mod/beamng_earth/shaders) and every shader file named in a ShaderData of ours, read as the
-- compiler reads them: what a file calls or includes must be defined by then. #1597: precip.h.hlsl of the game uses
-- uniform_sampler2D and leaves it to whoever includes it to include shaders/common/hlsl.h first; our drop shader did
-- not, so it never compiled, and the game quietly drew the drops without it. Then the two things that compile and still
-- draw nothing or garbage (seen in the game, Vulkan): a position handed on as POSITION, and a vertex without its colour.
-- Conditions (#ifdef ...) are followed as the compiler follows them, each shader from its own first line, and a shader
-- named in a ShaderData must have its main.
-- The game's files are not in the repo: GAME says what each one we use defines and needs. With the game installed (or
-- BNGE_GAME_DIR) the table is compared with the real files too, as a note only: the verdict is the same on every machine.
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

-- One shader from its first line on -> the problems found. files: path -> text of the mod's own files; stage: 'Vertex',
-- 'Pixel' (what the ShaderData names it as: it needs its main), or nil for a header.
local function compile(path, files, stage)
  local known, bad, depth = {}, {}, 0
  local macros, taken = {}, {}                  -- our own #defines (a macro of the game or the engine reads as not defined)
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
    local ifs = {}                              -- the open conditions: { on, done (a branch was taken), outer }
    local on = true
    local function holds(cond)
      local no, name = cond:match('^(!?)%s*defined%s*%(?%s*([%w_]+)%s*%)?%s*$')
      if name then return (macros[name] ~= nil) == (no == '') end
      local num = cond:match('^(%d+)%s*$')
      if num then return tonumber(num) ~= 0 end
      say(p, 'this test cannot read the condition "' .. cond .. '": teach it')
      return true
    end
    for line in (strip(text) .. '\n'):gmatch('([^\n]*)\n') do
      local dir, cond = line:match('^%s*#%s*(%a+)%s*(.-)%s*$')
      local inc = line:match('^%s*#%s*include%s*["<]([^">]+)[">]')
      local def, rest = line:match('^%s*#%s*define%s+([%w_]+)(.*)$')
      local c = ifs[#ifs]
      if dir == 'ifdef' or dir == 'ifndef' or dir == 'if' then
        c = { outer = on }
        if on then
          if dir == 'if' then on = holds(cond) else on = (macros[cond] ~= nil) == (dir == 'ifdef') end
        end
        c.done = on; ifs[#ifs + 1] = c
      elseif (dir == 'elif' or dir == 'else' or dir == 'endif') and not c then
        say(p, '#' .. dir .. ' without an #if')
      elseif dir == 'elif' then
        on = c.outer and not c.done and holds(cond)
        c.done = c.done or on
      elseif dir == 'else' then
        on = c.outer and not c.done
        c.done = true
      elseif dir == 'endif' then
        on = c.outer; ifs[#ifs] = nil
      elseif not on then                        -- a branch not taken: the variant that takes it is a shader of its own
      elseif dir == 'undef' then
        macros[cond] = nil; known[cond] = nil
      elseif inc then
        if not inc:match('^shaders/') then say(p, inc .. ': name it from shaders/ on, as the game\'s own files do') end
        walk(inc)
      else
        if def then known[def] = true; macros[def] = true; line = rest elseif dir then line = '' else taken[#taken + 1] = line end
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
    if #ifs > 0 then say(p, 'an #if without its #endif') end
    depth = depth - 1
  end
  walk(path)
  if not stage or not files[path] then return bad end
  local s = table.concat(taken, '\n')
  local out, args, sem = s:match('([%w_]+)%s+main%s*(%b())%s*([^{};]*){')
  if not out then say(path, 'no main() in it or in what it includes'); return bad end
  local function struct(name) return s:match('struct%s+' .. name .. '%s*(%b{})') end
  local inn = args:match('^%(%s*([%w_]+)') or ''
  if stage == 'Pixel' then
    if not sem:match('^:%s*SV_Target%d?%s*$') then say(path, 'main hands no SV_Target on: nothing is drawn') end
    if not struct(inn) then say(path, inn .. ', what main takes, is not declared') end
  else
    -- what the vertex shader takes and hands on (the game's precipitation vertex: position, colour, texture coordinate)
    if not (struct(out) or ''):find('SV_Position', 1, true) then say(path, out .. ' hands no SV_Position on: nothing is drawn') end
    local order = {}
    for semantic in (struct(inn) or ''):gmatch(':%s*([%w_]+)') do order[#order + 1] = semantic end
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
    for at, f in s:gmatch('()[\'"]/?(shaders/[%w_/%.]+%.hlsl)[\'"]') do
      named[f] = { by = p:match('[^/]+$'), stage = s:sub(1, at):match('.*DX(%a+)ShaderFile%s*=') }
    end
  end
end
local n = 0
for f, by in pairs(named) do
  n = n + 1
  check(by.stage == 'Vertex' or by.stage == 'Pixel', f .. ' (named in ' .. by.by .. '): as a vertex or a pixel shader?')
  local bad = compile(f, files, by.stage or 'Vertex')
  check(#bad == 0, f .. ' (named in ' .. by.by .. ') would not compile: ' .. table.concat(bad, '; '))
end
check(n >= 3, 'the drop shaders are found in the Lua: ' .. n)
for f in pairs(files) do
  if not named[f] then
    check(f:match('%.h%.hlsl$') ~= nil, f .. ' is named in a ShaderData, or a header')
    local bad = compile(f, files)
    check(#bad == 0, f .. ' would not compile: ' .. table.concat(bad, '; '))
  end
end

-- the check itself: what #1597 shipped first, and what the first tries in the game drew nothing or garbage with
local HEAD, NEAR = 'shaders/beamngEarth/precip.h.hlsl', 'shaders/beamngEarth/precipNear2V.hlsl'
local CABIN, PIXEL = 'shaders/beamngEarth/precipCabin2V.hlsl', 'shaders/beamngEarth/precipP.hlsl'
local function with(file, from, to, shader, stage)
  local t = {}
  for k, v in pairs(files) do t[k] = v end
  local a, b = t[file]:find(from, 1, true)
  if not a then check(false, 'this test changes a text that is not in ' .. file .. ': ' .. from); return -1 end
  t[file] = t[file]:sub(1, a - 1) .. to .. t[file]:sub(b + 1)
  return #compile(shader or NEAR, t, stage or 'Vertex')
end
check(with(HEAD, '#include "shaders/common/hlsl.h"', '') == 1, 'without hlsl.h: found')
check(with(NEAR, HEAD, 'shaders/common/precip.h.hlsl') == 2, 'the game\'s own header, no macro and no SV_Position: found')
check(with(HEAD, 'position : SV_Position', 'position : POSITION') == 1, 'a POSITION handed on: found')
check(with(NEAR, 'float4 unset    : COLOR;', '') == 1, 'a vertex without its colour: found')
local HLSL_H = '#include "shaders/common/hlsl.h"'
local ONLY_CABIN = '#ifdef BNE_CABIN_RAIN\n' .. HLSL_H .. '\n#endif'
check(with(HEAD, HLSL_H, ONLY_CABIN) > 0, 'hlsl.h only for the seat, the outside shader: found')
check(with(HEAD, HLSL_H, ONLY_CABIN, PIXEL, 'Pixel') > 0, 'hlsl.h only for the seat, the pixel shader: found')
check(with(HEAD, HLSL_H, ONLY_CABIN, CABIN) == 0, 'hlsl.h only for the seat, the seat shader: that one compiles')
check(with(HEAD, HLSL_H, '#if !defined(BNE_CABIN_RAIN)\n' .. HLSL_H .. '\n#else\n#endif', CABIN) > 0, 'the other way round: found')
check(with(HEAD, '#endif', '') > 0, 'an #if left open: found')
check(with(CABIN, '#include "' .. NEAR .. '"', '', CABIN) == 1, 'the seat shader without its include has no main: found')
check(with(PIXEL, 'main(', 'mainP(', PIXEL, 'Pixel') == 1, 'a pixel shader without its main: found')
check(with(NEAR, 'main(', 'mainV(') == 1, 'a vertex shader without its main: found')
check(with(PIXEL, ' : SV_Target', '', PIXEL, 'Pixel') == 1, 'a pixel shader without its target: found')
check(with(PIXEL, '#include "' .. HEAD .. '"', '', PIXEL, 'Pixel') > 0, 'a pixel shader without its include: found')
check(#compile('shaders/common/precipP.hlsl', files) == 2, 'the stock pixel shader alone: found')
check(#compile('x.hlsl', { ['x.hlsl'] = 'float4 main() : SV_Target { return noise9(1); }' }) == 1, 'an unknown call: found')
check(#compile('x.hlsl', { ['x.hlsl'] = '#include "shaders/common/other.hlsl"\n' }) == 1, 'an unknown file: found')

-- the table against the game's own files, where there is a game: notes, never a failure (another version of the game on
-- one machine must not change the verdict)
local home = os.getenv('HOME') or ''
for _, g in ipairs({ os.getenv('BNGE_GAME_DIR') or '', home .. '/.local/share/Steam/steamapps/common/BeamNG.drive' }) do
  if g ~= '' and read(g .. '/shaders/common/hlsl.h') then
    local notes = 0
    local function note(ok, what) if not ok then notes = notes + 1; print('NOTE (not a failure): the game no longer fits GAME: ' .. what) end end
    for p, e in pairs(GAME) do
      local s = read(g .. '/' .. p)
      note(s ~= nil, 'no ' .. p)
      s = strip(s or '')
      for _, d in ipairs(s ~= '' and e.defines or {}) do note(s:find('%f[%w_]' .. d .. '%f[^%w_]') ~= nil, p .. ' without ' .. d) end
      for _, d in ipairs(e.needs) do note(not s:find('#define%s+' .. d .. '%f[^%w_]'), p .. ' defines ' .. d .. ' itself') end
    end
    print('compared with ' .. g .. ': ' .. notes .. ' differences')
    break
  end
end
T.done('shaders')
