package.path = '../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local game, saved, writes = 'pl_PL', nil, 0
local clock, reads = 100, {}
os.time = function() return clock end
Lua = { getSelectedLanguage = function() return game end }
local messages = {
  ['catalogs.json'] = {en = {name = 'English'}, pl = {name = 'Polski'}, ['pl-PL'] = {name = 'Polski (PL)', aliases = {'pl'}}},
  ['en.json'] = {['test.greeting'] = 'Hello {name}', ['test.base'] = 'English',
    ['test.files'] = {one = '{count} file', other = '{count} files'}},
  ['pl.json'] = {['test.base'] = 'Po polsku'},
  ['pl-PL.json'] = {['test.greeting'] = 'Cześć {name}', ['test.base'] = 'Niepoprawne {value}',
    ['test.files'] = {one = '{count} plik', few = '{count} pliki', many = '{count} plików', other = '{count} pliku'}},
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
assert(i18n.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
assert(i18n.t('test.base') == 'Po polsku')
for count, expected in pairs({[1] = 'plik', [2] = 'pliki', [5] = 'plików', [21] = 'plików', [22] = 'pliki'}) do
  assert(i18n.t('test.files', { count = count }) == count .. ' ' .. expected)
end
assert(i18n.t('test.greeting') == 'Cześć —')
assert(i18n.setPreference('en') and writes == 1)
assert(not i18n.setPreference('../no'))
assert(i18n.t('test.base') == 'English')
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
assert(damaged.t('test.greeting', { name = 'Łódź' }) == 'Hello Łódź')
assert(damaged.t('test.missing') == '—')
assert(#damaged.report().issues == 2)
local failedReads = reads['pl-PL.json']
messages['pl-PL.json'] = polish
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads)
clock = clock + 3
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads + 1)
assert(damaged.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
-- (Codex r1 P2-9 on #1484) a nonempty regional catalog with no usable message is a failed read, not a loaded one:
-- English now, and the file is read again after the cooldown
messages['pl-PL.json'] = { ['test.greeting'] = 'Cześć {user}', ['test.base'] = 'Złe {value}', ['test.files'] = 'pliki',
  unknown = 'x' }
local unusable = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(unusable.t('test.greeting', { name = 'Łódź' }) == 'Hello Łódź')
local unusableReads = reads['pl-PL.json']
messages['pl-PL.json'] = polish
clock = clock + 3
unusable.gameLanguageChanged()
assert(reads['pl-PL.json'] == unusableReads + 1, 'an unusable catalog is read again after the cooldown')
assert(unusable.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
messages['en.json'] = false
local missingBase = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(missingBase.t('test.greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
messages['en.json'] = english
clock = clock + 3
missingBase.gameLanguageChanged()
assert(missingBase.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
-- (Codex r1 finding 4 on #1484 slice a) English needs a usable message of its own: a nonempty English catalog with none
-- is a failed read, read again after the cooldown, and the selected language is then checked against the recovered one
messages['en.json'] = { ['test.greeting'] = false }
local unusableBase = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(unusableBase.t('test.greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
local unusableBaseReads, unusableRegionalReads = reads['en.json'], reads['pl-PL.json']
messages['en.json'] = english
clock = clock + 3
unusableBase.gameLanguageChanged()
assert(reads['en.json'] == unusableBaseReads + 1, 'an unusable English catalog is read again after the cooldown')
assert(reads['pl-PL.json'] > unusableRegionalReads, 'the selected language is read again against the recovered English')
assert(unusableBase.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
-- (Codex r2 finding 3 on #1484 slice a) a host's error reply is no English catalog either: its entries must have the
-- catalogs' key form (as in Vue's i18nCore), not only a well-formed string checked against itself
for _, reply in ipairs({ { error = 'temporary' }, { 'temporary' }, { ['Error message'] = 'x', ['test.'] = 'x',
  ['Test.help'] = 'x', ['test..help'] = 'x', ['test.help.'] = 'x', ['test.h-lp'] = 'x' },
  -- (Codex r3 finding 3) a catalog whose only text is blank (NBSP, U+2800 braille blank, U+3000) is none either
  { ['test.greeting'] = '\194\160' }, { ['test.base'] = '\226\160\128' }, { ['test.base'] = ' \227\128\128' } }) do
  messages['en.json'] = reply
  local hostError = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
  assert(hostError.t('test.greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
  local hostErrorReads = reads['en.json']
  messages['en.json'] = english
  clock = clock + 3
  hostError.gameLanguageChanged()
  assert(reads['en.json'] == hostErrorReads + 1, 'an English host error reply is read again after the cooldown')
  assert(hostError.t('test.greeting', { name = 'Łódź' }) == 'Cześć Łódź')
end

do
local savedManifest, savedGame = messages['catalogs.json'], game
-- the game's own ids that are not language tags (the community translation mod's folders) pick a catalog exactly,
-- through catalogs.json gameLocales; Ukrainian and Czech plural rules
messages['catalogs.json'] = {en = {name = 'English'},
  ['ru-RU'] = {name = 'Русский', aliases = {'ru'}, gameLocales = {'ru_RU', 'ru_community', 'ruru_com'}},
  ['uk-UA'] = {name = 'Українська', aliases = {'uk'}, gameLocales = {'uk'}},
  ['cs-CZ'] = {name = 'Čeština', aliases = {'cs'}, gameLocales = {'cs'}}}
messages['ru-RU.json'] = {['test.base'] = 'По-русски'}
messages['uk-UA.json'] = {['test.base'] = 'Українською', ['test.files'] = {one = '{count} файл', few = '{count} файли', many = '{count} файлів', other = '{count} файлу'}}
messages['cs-CZ.json'] = {['test.base'] = 'Česky', ['test.files'] = {one = '{count} soubor', few = '{count} soubory', many = '{count} souboru', other = '{count} souborů'}}
game = 'ru_community'
local community = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(community.setPreference('auto'))
assert(community.language() == 'ru-RU', community.language())
assert(community.t('test.base') == 'По-русски')
for _, id in ipairs({'ruru_com', 'RU_RU'}) do
  game = id
  community.gameLanguageChanged()
  assert(community.language() == 'ru-RU', id)
end
game = 'uk'
community.gameLanguageChanged()
assert(community.language() == 'uk-UA')
for count, expected in pairs({[1] = 'файл', [3] = 'файли', [5] = 'файлів', [11] = 'файлів', [21] = 'файл', [22] = 'файли'}) do
  assert(community.t('test.files', { count = count }) == count .. ' ' .. expected, 'uk ' .. count)
end
game = 'cs'
community.gameLanguageChanged()
assert(community.language() == 'cs-CZ')
for count, expected in pairs({[1] = 'soubor', [3] = 'soubory', [5] = 'souborů', [21] = 'souborů', [1.5] = 'souboru'}) do
  assert(community.t('test.files', { count = count }) == count .. ' ' .. expected, 'cs ' .. count)
end
messages['catalogs.json'], game = savedManifest, savedGame
end

local manifest = messages['catalogs.json']
messages['catalogs.json'] = nil
local boot = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(boot.language() == 'en' and not boot.setPreference('pl-PL'))
local missingReads, revision = reads['catalogs.json'], boot.revision
for _ = 1, 25 do assert(boot.t('test.base') == 'English') end
assert(reads['catalogs.json'] == missingReads and boot.revision == revision)
clock = clock + 3
messages['catalogs.json'] = {en = false, ['pl-PL'] = {name = 'Polish'}}
boot.gameLanguageChanged()
assert(boot.language() == 'en' and reads['catalogs.json'] == missingReads + 1 and boot.revision == revision)
messages['catalogs.json'] = manifest
assert(boot.language() == 'en')
clock = clock + 3
assert(boot.language() == 'pl-PL' and boot.revision > revision)
assert(boot.setPreference('pl-PL') and boot.t('test.greeting', {name = 'city'}) == 'Cześć city')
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

-- (Codex r3 finding 3 on #1484 slice a) a locale list naming a language with a blank name is no list (as in Vue's
-- validLocaleList): English meanwhile, the saved choice kept, the list read again
for _, name in ipairs({' ', '\194\160', '\226\160\128', '\227\128\128', '\226\128\139'}) do
  saved = {language = 'pl-PL'}
  messages['catalogs.json'] = {en = {name = 'English'}, ['pl-PL'] = {name = name}}
  local blankName = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
  assert(blankName.language() == 'en' and blankName.preference() == 'pl-PL', 'blank name ' .. name)
  local blankReads = reads['catalogs.json']
  messages['catalogs.json'] = manifest
  clock = clock + 3
  assert(blankName.language() == 'pl-PL' and blankName.preference() == 'pl-PL', 'recovered ' .. name)
  assert(reads['catalogs.json'] == blankReads + 1)
end
saved = {language = 'auto'}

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
  messages[tag .. '.json'] = {['test.files'] = forms}
end
messages['es-ES.json']['test.base'] = 'Sibling'
messages['pt-BR.json']['test.base'] = 'Sibling'
messages['zh-Hans.json']['test.base'] = 'Sibling'

local multilingual = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(multilingual.setPreference('auto'))
for _, case in ipairs(regional) do
  local tag, gameTag, _, counts = unpack(case)
  game = gameTag
  multilingual.gameLanguageChanged()
  assert(multilingual.language() == tag, gameTag)
  for count, form in pairs(counts) do
    assert(multilingual.t('test.files', {count = count}) == count .. '/' .. form, tag .. '/' .. count)
  end
  if tag == 'es-419' or tag == 'pt-PT' or tag == 'zh-Hant' then
    assert(multilingual.t('test.base') == 'English', tag)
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
  '\255\254', '\204\129\204\129',
  -- (Codex r2 finding 1: U+30FB KATAKANA MIDDLE DOT x3, U+3099 a combining mark, U+00B7, U+2E3A, U+FF5E)
  '\227\131\187\227\131\187\227\131\187', '\227\130\153', '\194\183', '\226\184\186', '\239\189\158'}) do
  assert(not multilingual.readable(text), text)
end
assert(not multilingual.readable(nil) and not multilingual.readable(3))
local guarded = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
for _, shown in ipairs({'…', '\226\128\139', '\227\133\164', ' — ', '\226\128\166\226\128\139'}) do
  guarded.t = function() return shown end
  assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Kept 90 days', shown)
end
for _, shown in ipairs({'\227\131\187\227\131\187\227\131\187', '\227\130\153',
  -- (Codex r2 finding 2: the untranslated key with an invisible or blank suffix or prefix is still the key)
  'report.upload.privacy\226\128\139', '\239\187\191report.upload.privacy', 'report.upload.privacy\227\128\128',
  ' report.upload.privacy\194\173 '}) do
  guarded.t = function() return shown end
  assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Kept 90 days', shown)
end
assert(not guarded.readable('welcome.x\226\128\139', 'welcome.x') and guarded.readable('welcome.x', 'other.key'))
guarded.t = function() return 'Przechowywane 90 dni' end
assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Przechowywane 90 dni')
guarded.t = function() return '保存期間は90日' end
assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == '保存期間は90日')
-- (Codex r3 findings 2 and 3 on #1484 slice a) two rules, the same as Vue's (i18nCore visible / untranslated):
-- blank = nothing that shows (spaces incl. NBSP and U+3000, controls, invisible code points, fillers, U+2800 braille
-- blank); the untranslated key = the text's letters, digits and dots are the key's, whatever else surrounds them
assert(type(guarded.visible) == 'function' and type(guarded.untranslated) == 'function')
for _, text in ipairs({'', ' ', '\194\160', '\226\160\128', '\227\128\128', '\226\128\139\239\187\191',
  '\227\133\164', '\t\n', '\1', '\194\160\226\160\128 '}) do
  assert(not guarded.visible(text), 'blank: ' .. text)
end
assert(not guarded.visible(nil) and not guarded.visible(3))
for _, text in ipairs({'%', '\194\176', '\226\134\146', '\226\128\148', 'km/h', 'a', ' \194\183 '}) do
  assert(guarded.visible(text), 'visible: ' .. text)
end
for _, disguise in ipairs({'\226\160\128', '\226\128\139', '\194\160', ' ', '\227\128\128', '!', '\204\129',
  '\226\160\128\226\160\128'}) do
  for _, text in ipairs({'welcome.x' .. disguise, disguise .. 'welcome.x'}) do
    assert(guarded.untranslated(text, 'welcome.x'), 'untranslated: ' .. text)
    assert(not guarded.readable(text, 'welcome.x'), 'not readable: ' .. text)
  end
end
for _, text in ipairs({'welcome.y', 'Witaj', 'welcomex', 'welcome.x.y', ''}) do
  assert(not guarded.untranslated(text, 'welcome.x'), text)
end
for _, shown in ipairs({'report.upload.privacy\226\160\128', '\226\160\128report.upload.privacy',
  'report.upload.privacy\194\160', 'report.upload.privacy\226\128\139'}) do
  guarded.t = function() return shown end
  assert(guarded.critical('report.upload.privacy', nil, 'Kept 90 days') == 'Kept 90 days', shown)
end
-- an ordinary key accepts a symbol-only translation, a critical text does not; a blank one is no message at all
game, saved = 'pl_PL', nil
local polishBase = messages['pl-PL.json']['test.base']
messages['pl-PL.json']['test.base'] = '%'
local symbols = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(symbols.language() == 'pl-PL')
assert(symbols.t('test.base') == '%', 'a symbol-only translation is a translation')
assert(symbols.critical('test.base', nil, 'English') == 'English', 'but not a disclosure')
messages['pl-PL.json']['test.base'] = '\194\160'
local blankValue = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(blankValue.t('test.base') == 'Po polsku', 'a blank translation falls back (pl, then English)')
messages['pl-PL.json']['test.base'] = polishBase
-- a language tag is trimmed of ASCII spaces only (Vue's normalizeLocale does the same)
assert(guarded.normalize(' pl_PL\t') == 'pl-pl' and guarded.normalize('\194\160pl-PL') == '')
-- (Codex r3 finding 4 on #1484 slice a) ImGui hides everything after '##' (and '###') in a widget label, so a label
-- translation holding one falls back to English; a single '#' is ordinary text
assert(type(guarded.label) == 'function', 'i18n.label exists')
local loc = '39.28000, -76.59000'
guarded.t = function(_, params) return '##' .. params.location end
assert(guarded.label('report.upload.position', {location = loc}, 'Exact location: ' .. loc) == 'Exact location: ' .. loc,
  "'##{location}' hides the disclosure")
for _, shown in ipairs({'##Send', '###x', 'Wyślij##x'}) do
  guarded.t = function() return shown end
  assert(guarded.label('report.upload.action', nil, 'Send') == 'Send', shown)
end
guarded.t = function() return 'Wyślij #1' end
assert(guarded.label('report.upload.action', nil, 'Send') == 'Wyślij #1', 'a single # is kept')
assert(guarded.critical('report.upload.action', nil, 'Send') == 'Wyślij #1')
print('test_i18n: preference, regional fallback, plural rules and catalog recovery passed')
