package.path = '../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local game, saved, writes = 'pl_PL', nil, 0
local clock, reads = 100, {}
os.time = function() return clock end
Lua = { getSelectedLanguage = function() return game end }
local messages = {
  ['catalogs.json'] = {en = {name = 'English'}, pl = {name = 'Polski'}, ['pl-PL'] = {name = 'Polski (PL)', aliases = {'pl'}}},
  ['en.json'] = {greeting = 'Hello {name}', base = 'English', files = {one = '{count} file', other = '{count} files'}},
  ['pl.json'] = {base = 'Po polsku'},
  ['pl-PL.json'] = {greeting = 'Cześć {name}', base = 'Niepoprawne {value}',
    files = {one = '{count} plik', few = '{count} pliki', many = '{count} plików', other = '{count} pliku'}},
}
function jsonReadFile(path)
  if path == '/settings/beamngEarth-language.json' then return saved end
  local name = path:match('[^/]+$')
  reads[name] = (reads[name] or 0) + 1
  return messages[name]
end
function jsonWriteFile(path, value, _, _, atomic)
  assert(path == '/settings/beamngEarth-language.json' and atomic)
  writes, saved = writes + 1, value
  return true
end
local i18n = require('beamngEarth/i18n')
assert(i18n.preference() == 'auto')
assert(i18n.language() == 'pl-PL')
assert(i18n.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
assert(i18n.t('base') == 'Po polsku')
for count, expected in pairs({[1] = 'plik', [2] = 'pliki', [5] = 'plików', [21] = 'plików', [22] = 'pliki'}) do
  assert(i18n.t('files', { count = count }) == count .. ' ' .. expected)
end
assert(i18n.t('greeting') == 'Cześć —')
assert(i18n.setPreference('en') and writes == 1)
assert(not i18n.setPreference('../no'))
assert(i18n.t('base') == 'English')
local reloaded = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(reloaded.preference() == 'en')
assert(reloaded.setPreference('auto'))
game = 'fr_CA'
reloaded.gameLanguageChanged()
assert(reloaded.language() == 'en')
game = 'pl_PL'
local polish, english = messages['pl-PL.json'], messages['en.json']
messages['pl-PL.json'] = false
local damaged = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(damaged.t('greeting', { name = 'Łódź' }) == 'Hello Łódź')
assert(damaged.t('missing') == '—')
assert(#damaged.report().issues == 2)
local failedReads = reads['pl-PL.json']
messages['pl-PL.json'] = polish
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads)
clock = clock + 3
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads + 1)
assert(damaged.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
-- (Codex r1 P2-9 on #1484) a nonempty regional catalog with no usable message is a failed read, not a loaded one:
-- English now, and the file is read again after the cooldown
messages['pl-PL.json'] = { greeting = 'Cześć {user}', base = 'Złe {value}', files = 'pliki', unknown = 'x' }
local unusable = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(unusable.t('greeting', { name = 'Łódź' }) == 'Hello Łódź')
local unusableReads = reads['pl-PL.json']
messages['pl-PL.json'] = polish
clock = clock + 3
unusable.gameLanguageChanged()
assert(reads['pl-PL.json'] == unusableReads + 1, 'an unusable catalog is read again after the cooldown')
assert(unusable.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
messages['en.json'] = false
local missingBase = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(missingBase.t('greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
messages['en.json'] = english
clock = clock + 3
missingBase.gameLanguageChanged()
assert(missingBase.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
-- (Codex r1 finding 4 on #1484 slice a) English needs a usable message of its own: a nonempty English catalog with none
-- is a failed read, read again after the cooldown, and the selected language is then checked against the recovered one
messages['en.json'] = { greeting = false }
local unusableBase = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(unusableBase.t('greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
local unusableBaseReads, unusableRegionalReads = reads['en.json'], reads['pl-PL.json']
messages['en.json'] = english
clock = clock + 3
unusableBase.gameLanguageChanged()
assert(reads['en.json'] == unusableBaseReads + 1, 'an unusable English catalog is read again after the cooldown')
assert(reads['pl-PL.json'] > unusableRegionalReads, 'the selected language is read again against the recovered English')
assert(unusableBase.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')

local manifest = messages['catalogs.json']
messages['catalogs.json'] = nil
local boot = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(boot.language() == 'en' and not boot.setPreference('pl-PL'))
local missingReads, revision = reads['catalogs.json'], boot.revision
for _ = 1, 25 do assert(boot.t('base') == 'English') end
assert(reads['catalogs.json'] == missingReads and boot.revision == revision)
clock = clock + 3
messages['catalogs.json'] = {en = false, ['pl-PL'] = {name = 'Polish'}}
boot.gameLanguageChanged()
assert(boot.language() == 'en' and reads['catalogs.json'] == missingReads + 1 and boot.revision == revision)
messages['catalogs.json'] = manifest
assert(boot.language() == 'en')
clock = clock + 3
assert(boot.language() == 'pl-PL' and boot.revision > revision)
assert(boot.setPreference('pl-PL') and boot.t('greeting', {name = 'city'}) == 'Cześć city')
local readsOnRecovery = reads['pl-PL.json']
clock = clock + 3
boot.gameLanguageChanged()
assert(boot.language() == 'pl-PL' and reads['pl-PL.json'] == readsOnRecovery)

messages['catalogs.json'] = {}
local recovery = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(recovery.preference() == 'pl-PL' and recovery.language() == 'en')
local beforeWrites = writes
messages['catalogs.json'] = manifest
clock = clock + 3
assert(recovery.language() == 'pl-PL' and recovery.preference() == 'pl-PL' and writes == beforeWrites)
assert(recovery.setPreference('auto'))

local regional = {
  {'de-DE', 'de_DE', {}, {[0] = 'other', [1] = 'one', [2] = 'other'}},
  {'es-ES', 'es_ES', {'es'}, {[0] = 'other', [1] = 'one', [1000000] = 'many'}},
  {'es-419', 'es_MX', {'es-MX'}, {[0] = 'other', [1] = 'one', [1000000] = 'many'}},
  {'fr-FR', 'fr_FR', {'fr'}, {[0] = 'one', [1.5] = 'one', [2] = 'other', [1000000] = 'many'}},
  {'pt-BR', 'pt_BR', {'pt'}, {[0] = 'one', [1.5] = 'one', [2] = 'other', [1000000] = 'many'}},
  {'pt-PT', 'pt_PT', {}, {[0] = 'other', [1] = 'one', [1.5] = 'other', [1000000] = 'many'}},
  {'ru-RU', 'ru_RU', {'ru'}, {[0] = 'many', [1] = 'one', [2] = 'few', [5] = 'many', [11] = 'many',
    [12] = 'many', [21] = 'one', [-22] = 'few', [1.5] = 'other'}},
  {'ja-JP', 'ja_JP', {'ja'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'ko-KR', 'ko_KR', {'ko'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'zh-Hans', 'zh_Hans', {'zh', 'zh-CN'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'zh-Hant', 'zh_TW', {'zh-TW'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
}
for _, case in ipairs(regional) do
  local tag, _, aliases, counts = unpack(case)
  local forms = {}
  for _, form in pairs(counts) do forms[form] = '{count}/' .. form end
  forms.other = '{count}/other'
  messages['catalogs.json'][tag] = {name = tag, aliases = aliases}
  messages[tag .. '.json'] = {files = forms}
end
messages['es-ES.json'].base = 'Sibling'
messages['pt-BR.json'].base = 'Sibling'
messages['zh-Hans.json'].base = 'Sibling'

local multilingual = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(multilingual.setPreference('auto'))
for _, case in ipairs(regional) do
  local tag, gameTag, _, counts = unpack(case)
  game = gameTag
  multilingual.gameLanguageChanged()
  assert(multilingual.language() == tag, gameTag)
  for count, form in pairs(counts) do
    assert(multilingual.t('files', {count = count}) == count .. '/' .. form, tag .. '/' .. count)
  end
  if tag == 'es-419' or tag == 'pt-PT' or tag == 'zh-Hant' then
    assert(multilingual.t('base') == 'English', tag)
  end
end
assert(multilingual.setPreference('pt-PT'))
game = 'zh_Hans'
multilingual.gameLanguageChanged()
assert(multilingual.language() == 'pt-PT')
-- (Codex r1 P2-1 on #1484) text for BeamNG's toasts and dialog bodies (BBCode, then a Vue template compile)
assert(multilingual.literal('a <b>{{x}}</b> [b]y[/b] & z<br><br>next<br/>line') ==
  'a &lt;b&gt;&#123;&#123;x&#125;&#125;&lt;/b&gt; &#91;b&#93;y&#91;/b&#93; &amp; z\n\nnext\nline')
assert(multilingual.literal(nil) == nil and multilingual.literal('plain') == 'plain')
-- (Codex r1 P2-2 on #1484 slice a) one readability rule, the Vue one's (i18nCore readable): a letter or digit that is
-- not a filler or an invisible character; any non-ASCII byte is not enough (… or a zero-width space let a privacy
-- disclosure vanish while Send stayed usable)
assert(type(multilingual.readable) == 'function', 'i18n.readable')
for _, text in ipairs({'Hello', 'Łódź', '日本語', 'Привет', 'مرحبا', '2', ' a '}) do
  assert(multilingual.readable(text), text)
end
for _, text in ipairs({'', '   ', '—', '…', ' ... !!! ', '\226\128\139', '\227\133\164', '\225\133\159\225\133\160',
  '\239\190\160', '\194\173', '\239\187\191', '\226\160\128', '\240\159\153\130', '\227\133\164\226\128\139 \194\173',
  '\255\254', '\204\129\204\129'}) do
  assert(not multilingual.readable(text), text)
end
assert(not multilingual.readable(nil) and not multilingual.readable(3))
local guarded = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
for _, shown in ipairs({'…', '\226\128\139', '\227\133\164', ' — ', '\226\128\166\226\128\139'}) do
  guarded.t = function() return shown end
  assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Kept 90 days', shown)
end
guarded.t = function() return 'Przechowywane 90 dni' end
assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Przechowywane 90 dni')
guarded.t = function() return '保存期間は90日' end
assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == '保存期間は90日')
print('test_i18n: preference, regional fallback, plural rules and catalog recovery passed')
