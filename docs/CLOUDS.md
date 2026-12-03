# tq180 Clouds: what the game has, what we drive, how to get regional far clouds (2026-11-30, read-only research)

G = ~/.local/share/Steam/steamapps/common/BeamNG.drive (0.40.x, buildbot 312033). [U] = unverified. [M] = measured in game (tq180 probes, Deck, 2026-12-01; §6). [O] = still open.

Updated 2026-12-01 (tq181) with the probe results: §1 markers, new §1a, and §4-§6 revised. Sibling notes CLOUDS_C.md, CLOUDS_W.md, FARCLOUDS_D.md and DESIGN.md are in ~/bnge-tests/s2 (not in the repo); FARCLOUDS_D.md §4.1 still uses the old 12 → 6 mi band.

## 1. What the game has
- **One global volumetric cloud system** ("SimpleVolumetricClouds", engine strings), drawn through the `CloudLayer` class. It ray-marches one slab on a sphere: G/shaders/common/clouds/include/cloudCommon.h.hlsl:206-260. The density at any point comes from a **2D weather map** (RGBA8: R = coverage, G = precipitation, B = cloud type, where 0 = stratus and 1 = cumulonimbus). The map is sampled in world km with wrap: `uv = (p.xy + wind)/weatherWorldScaleKm + weatherOffset` (cloudCommon.h.hlsl:215-219). The global `coverage` slider only adds a bias on top: `saturate(R - 0.5 + remap(cov^0.8, -0.5..1.6))` (:217). G is not used for density (:219). B shapes the height profile (:230) and masks cirrus (:318-325).
- **The weather map is procedural only.** A compute shader fills it from a seed: G/shaders/common/clouds/cloudWeather2D.cs.hlsl:17-44 (fbm noise, normalised by cloudWeatherNorm.h.hlsl). It is a GPU texture called "SimpleVolumetricCloudsWeatherMap". Lua can only call `CloudLayer.regenerateWeatherMap(seed)` and `get/setWeatherOffsetKm` (environment.lua:952-997). There is no Lua path to upload or load a map; I searched G/lua for texture-write APIs and found only GBitmap, which writes files. The stock level load also regenerates the map with a random seed (environment.lua:1846).
- **Lua-settable fields.**
  - Per object: `coverage`, `windDirection`, `altitudeKm`, `cirrusAltitudeKm`, `cirrusCoverage`, `cirrusDensity`, `windSpeed`, plus the legacy `texture`, `Textures[3]`, `height`, `baseColor` and `exposure`. `exposure` is deprecated (environment.lua:1055).
  - Class-wide statics: `volumetricEnabled`, `vrtDownsampleFactor`, `shadowLutUpdateGroupSize`, `stepCount`, `sunShadowStepCount` (editor/rendererComponents.lua:744-800, screenshot.lua:958-963).
  - Debug-only, with no Lua field: layer height, density scale, max distance (km), weather scale (km), phase/scatter terms, density fade-in. Their labels are engine ImGui strings ("Layer height (km)", "Weather scale (km)", "Max distance (km)"; BinLinux/BeamNG.drive.x64, file offsets ~56595324-56595924), and they match `CloudBufferData` in include/cloudCommonStructs.h.hlsl:27-79.
  - So tall cumulonimbus, the map's world size and the draw distance cannot be set from Lua.
- **Free extras:**
  - Cloud shadows: a sun transmittance cookie (clouds/cloudSunTransmittanceCookie.cs.hlsl) is read by lighting/advanced/vectorLightP.hlsl:59, water/waterP.hlsl:265, particles/particles.h.hlsl:190 and material/shadergen/permutations.h.hlsl:112. Coverage 3 darkens the whole scene and removes hard sun shadows [M, P8], so our weather.lua:18-19 comment "the game's clouds cast no shadows" is stale (follow-up below). Whether a patchy cover casts patchy shadows on the ground is [O].
  - Reflections: there is a "CloudLayerReflectionScratch" target [U].
  - Mesh depth: the composite pass reads scene depth (cloudTraceAndCompose.cs.hlsl:17), so meshes sort correctly against the clouds.
- **Legacy and other objects:**
  - `BasicClouds`: 3 scrolling textures, follows the camera, "not affected by scene lighting" (engine docstring; editor/createObjectTool.lua:684-695).
  - The legacy 2D CloudLayer dome shader still ships (G/shaders/common/cloudLayerP.hlsl:52-98), but with volumetricEnabled=false the sky is plain clear, no clouds: the dome does not draw with the default texture [M, P3]. BasicClouds and a custom DDS on the dome were not tested [O].
  - Atmosphere classes in the engine: ScatterSky, SkyBox, TimeOfDay, Precipitation, ForestWindEmitter. There is no Lightning class (storm.lua draws its own) and no fog volume class (fog is LevelInfo height fog).
  - Stock cloud art: art/skies/clouds/cloud1-3.png and clouds_normal_displacement.png.
- **Shader edits:**
  - A mod cannot override shaders/common/*: our skypatch.py says "copies ... put in our mod (the game never read them)". The launcher patches the install in place. The game's compiled-shader cache (temp/shaders/shaders.vk.db) seemed keyed by shader path, stage and macros, not the text (tq260 game test: native Vulkan, 0.40.6, one PC; an edited include and an edited top-level file both kept the old SPIR-V). The launcher's own native Linux spawns (start_game, direct_start) pass `-noLoadShaderCache` (tq262), inserted right after the program and never deduplicated (a player's own copy in Steam's launch options makes two; the game's handling of a repeated option is untested): in the one test (tq260, one PC, native Vulkan) the game skipped its cache load and compiled from the text it opened (+~3 s to "Level loaded" on gridmap_v2, warm Mesa cache, two runs), then wrote its cache again. It should help with the black objects from orbit, but that is not confirmed (not verified visually per start), and whether later unflagged starts stay right is unverified (no flagged-to-unflagged round trip tested). The launcher's "Shader cache" row states only that it passed the flag; nothing reads the game's log for confirmation (the watcher was deleted in the r262 cut: a shared log does not prove which start wrote it). Steam/Proton/Windows/already-running/--no-game starts get a static "<who>: shader-cache freshness unknown" row (who: "the launcher handed the start to Steam", "the launcher did not add -noLoadShaderCache", "BeamNG.drive was already running", "you start BeamNG.drive yourself") only when the sky patch ran (skypatch.apply 'patched', 'current' or 'failed'; no row with --keep-mod, 'skipped' or an exception in the patch step), and the README's manual step (the game's default cache folder; shaders.db, shaders.d3d12.db + pipelinecache.d3d12.db, shaders.vk.db + pipelinecache.vk.db, game closed; a stale shaders.d3d12.db kept objects black above the atmosphere on D3D12, tq249). The shader-cache feature never opens, lists, moves or deletes anything in temp/shaders.
  - So a cloud-shader patch is possible, but it still has no input channel for radar data. The weather pass gets only seed and dim (cloudWeather2D.cs.hlsl:6-11).

## 1a. Measured engine facts (tq180 probes, Deck, 2026-12-01)
Source: ~/bnge-tests/s2/cloudprobes/RESULTS.md (images and montages next to it; decisive: montage-decisive.jpg). NYC, camera 2 m over the ground looking up 40-50 deg, or 4 m looking at the horizon.
- **One deck only.** Only the first CloudLayer draws. A second CloudLayer (alt 4.0, cov 1.2) next to bngEarthClouds (alt 1.8, cov 1.0) gives a picture identical to the first alone (mean abs diff 0.2/255). With the first hidden (isRenderEnabled=false) the second draws nothing: clear sky. First at alt 6 + second at alt 3: you see the first's alt-6 deck. Extra objects cannot add decks. altitudeKm does change the look (1.0 = big close cumulus, 3 = small pale ones, 6 = a different pattern), because the map is sampled where the ray meets the slab.
- **The weather map wraps every 200 km of offset.** Offsets 0 = 200 = 400, 50 = 250 and 100 = 300 = 500 km are pixel-identical (diff ≤ 0.6/255); 10/25/75/150 differ. So weatherWorldScaleKm = 200 km in offset units (uv = offset km / 200), and 1 ground km = 1 offset km (matches the rebase shift in sky.lua; its metres/1000 scale still worth a re-read).
- **regenerateWeatherMap(seed) is deterministic, and the seed is mandatory.** Seed 1 twice and seed 2 twice give identical patterns (diff 0.3 and 0.6); seeds 1/2/12345 all differ. Calling it with no seed fails in the engine ("number expected, got no value"); core_environment wraps it with a random seed, and the level load picks a random seed, so without our own regenerate the pattern differs every session. The new pattern appears at once (no cross-fade seen ~35 s later): expect a pop. Same seed on another GPU or on Windows is [O].
- **volumetricEnabled=false gives a plain clear sky.** No legacy dome with the default texture (see §1). So clouds=Disabled (preset Lowest) means no stock clouds at all.
- **Draw distance is short.** At coverage 1.1 the clouds fade out below roughly 5-8 deg elevation, i.e. about 6-12 mi (10-20 km) out for a 1.8 km deck. At coverage 3 the low sky is a pale haze with no cloud shapes at pitch 1.7 deg. Rough: three shots.
- **Wind drift** is ~0.1 km/s per unit windSpeed, along +x (P1/P4).
- **Lua API** on CloudLayer is only get/setWeatherOffsetKm and regenerateWeatherMap(seed) (P1); no scale, max distance or layer height field (as §1 said).
- **Ground light.** Coverage 3 vs 0 over the same Manhattan view: mean luma 126 → 91 and hard sun shadows vanish; back at 0 it is bright with hard shadows again (121). Patchy shadows under a patchy cover were not shown (uniform cover, world still streaming) [O].
- **Follow-up note (not done here; no Lua edited):** weather.lua:18-19 says "the game's clouds cast no shadows, so under overcast the car kept a sharp sun shadow". That is stale for the volumetric deck at high coverage; correct the comment, and re-check whether the ScatterSky.brightness dimming on top of the engine's own dimming now over-darkens overcast, in a separate change.

## 2. Sliders → fields
The Environment panel (ui-vue/src/modules/environmentControls/components/envPanels/EnvWeather.vue) has:
- Cloud cover 0-3 (:39-50) → `CloudLayer.coverage` (environment.lua:901-909).
- Wind speed 0-10 (:17-27) → `CloudLayer.windSpeed` (:886-893).
- Cloud wind direction → `windDirection` (:918-926).
- "Regenerate clouds" → `regenerateWeatherMap()` with a random seed (:470-472).

All of these write only the first CloudLayer found (environment.lua:884, getObject :56).

Graphics "Clouds" quality (core/settings/graphic.lua:1562-1585): Disabled sets volumetricEnabled=false; Low/Normal/High set downsample 8/6/4 and shadow-LUT group 8/4/2. Presets: Lowest = Disabled (settingsPresets.json:17), SteamDeck = Low (:132). **Players on Lowest see no volumetric clouds at all.**

## 3. What our mod drives today
- sky.lua:252-358 creates `bngEarthClouds` if the level has none. It keeps the base CLOUD_ABOVE_KM over the ground under the player (re-tuned every 5 s) and shifts the weather offset on rebase (:319-341).
- weather.lua: coverage from Open-Meteo through COVERAGE_CURVE (weather.lua:70-83; the rows above 0.19 are uncalibrated). Also cirrus (:84-86, 247-250), drift from the wind aloft (:108-110) and hiding above 12 km (:103-107).
- spaceclouds.lua: a translucent DDS shell of GIBS satellite clouds, shown only above 12 km. This is our precedent for mesh clouds with server-made DDS.
- storm.lua: its own strike glow cards at the cloud base (storm.lua:406-414, 517).
- Earlier research: docs/research/2026-10-10-real-weather.md §2.2 and weather-probe-results.md:29 and :50-56. Cost there was p50 8.24 / 8.36 / 8.53 ms at coverage 0 / 0.5 / 0.9. The map pattern sets the amount and "no overcast" was reachable.

## 4. Options beyond the sliders
- **A. Stock Lua only: one deck with a chosen seed and offset.** Low fidelity, no new cost.
  - The one deck's coverage, cirrus and altitude come from radar at the camera (S2 wxcam "coverage target"). Only the first CloudLayer counts [M], so there is one deck and one set of statics; extra CloudLayer objects are pointless.
  - We call `regenerateWeatherMap(seed)` ourselves with a fixed seed after the level load (the load uses a random seed [M]), then set the offset. Same seed + same offset = same pattern [M], so the sky is reproducible across sessions; across GPUs and on Windows it is [O].
  - Optional trick: pick seed and offset so a cloud-rich part of the map lies where radar has cloud. The map repeats every 200 km (124 mi) of offset [M], which is fine for a view of 6-12 mi (10-20 km). It cannot place specific storms, and changing the seed pops (no cross-fade [M]), so regenerate only at load or behind a loading screen.
  - Drift: windSpeed moves the map ~0.1 km/s per unit along +x [M]; to keep a chosen pattern in place, set windSpeed 0 or counter-shift the offset.
- **B. S2 farclouds sector meshes** (≤ 48, cdaez.rs). Still needed: the volumetric deck only draws to about 6-12 mi (10-20 km) [M, rough], so anything beyond that needs B. Works stock on every preset, including clouds=Disabled (which shows no clouds at all [M]) and Deck.
  - Cloud shadows: B casts none. The volumetric deck does dim the scene [M], so under B-only sky (clouds Disabled) the ground stays sunny. Lighting, day/night, haze and fade into the volumetric deck all have to be done in our material. Height fog thins with z, so far cards at 3-8 km get almost no haze (sceneFog note in weather.lua:10).
  - Main cost is translucent overdraw. The S2 budget is ≤ 0.5 ms GPU on Deck Handheld (DESIGN.md:109).
- **C. Engine patch "weather map feed"** (gcpatch style: masked signature scan, memory-only, off switch; tools/gcpatch). Phase B in CLOUDS_C.md / CLOUDS_W.md.
  - The fed map is one wrapping tile: with the stock scale it covers 200 km (124 mi) of offset and repeats [M]. The server builds an integer RGBA8 map, R = coverage from radar/model and B = type from dBZ/echo top, resampled to that 200 km tile and published as bytes so it is deterministic. The mod moves the offset with the player in km (1 ground km = 1 offset km [M]). The patch writes it into SimpleVolumetricCloudsWeatherMap instead of the procedural fill. The engine already loads cloud noise from DDS ("/temp/art/clouds/volCloudNoise_BC5_mips.dds", same string block), so a DDS load hook is plausible [U].
  - The engine draws only about 6-12 mi (10-20 km) of that tile [M, rough]. So either the patch also raises maxDistanceKm (no Lua field; the CloudBufferData default) and checks cost, or C is accepted as near-field only and B does the rest. Changing weatherWorldScaleKm is optional, not needed for the feed.
  - Validation: regenerate(seed) is deterministic [M], so a first patch can read back the procedural map for a known seed and compare it with a fed copy of the same bytes; identical pictures prove the feed path before any radar data goes in.
  - Payoff: real volumetric storms at their true positions, with lighting and at least the scene dimming [M] (patchy shadows [O]), at no extra GPU cost inside the draw distance.
  - Risks: Linux and Windows each need their own patch; breaks on game updates; wind drift (~0.1 km/s per unit windSpeed along +x [M]) must be set to 0 or cancelled in the offset to keep cells ground-locked; the map wraps at the 200 km tile edge, so the server must re-centre the tile before the player nears an edge.
- **D. Hybrid (recommended end state):** C (or A) inside the volumetric draw distance, B beyond it and wherever the patch is off or clouds are Disabled. They cross-fade at about 5-6 mi (8-10 km), not the old S2 12 → 6 mi band, because the deck fades out at 6-12 mi (10-20 km) [M, rough]. If the patch later raises maxDistanceKm, the band moves out with it.

## 5. Recommendation
- **Ship B behind the `radar` part, as S2 J6 plans.** It works for every player and is the only path past ~6-12 mi (10-20 km).
- **A now, cheap:** fixed seed + chosen offset in sky.lua (default-off at first), so the near sky is reproducible; windSpeed policy decided with it.
- **C reverse-engineering continues offline** (CLOUDS_C.md / CLOUDS_W.md). Probes P6/P7 are answered [M]; the feed design must target one 200 km wrapping tile and either raise maxDistanceKm or stay near-field.
- **Friday stretch, minimal risk:**
  - Add a dev-only, default-off `farclouds.test()` command. It spawns 1-3 hand-placed sector meshes, reusing spaceclouds' translucent DDS material path.
  - Run it in one broker session together with the remaining probes below.
  - No default-on code and no radar dependency.

## 6. Probes (P1-P4, P6-P8 run on the Deck 2026-12-01; results in §1a)
- **P1:** fields and statics. [M] Lua API is only get/setWeatherOffsetKm + regenerateWeatherMap(seed); no scale, distance or height fields.
- **P2:** a second CloudLayer. [M] Not drawn; only the first CloudLayer counts.
- **P3:** volumetricEnabled=false. [M] Plain clear sky, no legacy dome with the default texture. BasicClouds with a custom DDS (lit at night?) [O].
- **P4:** drift. [M] ~0.1 km/s per unit windSpeed along +x.
- **P5:** translucent cards at 30 / 60 / 100 km and 3 / 8 km z: occlusion by the volumetric clouds, haze, night look, water reflection, GPU ms on PC, Deck and Windows. [O] Not run; belongs with `farclouds.test()`.
- **P6:** draw distance at coverage 1.1. [M, rough] Fade below ~5-8 deg elevation, about 6-12 mi (10-20 km) for a 1.8 km deck; three shots. A more careful horizon series would firm up the D band. Seed determinism: [M] same seed = same pattern on one device.
- **P7:** offset steps. [M] Period 200 km of offset; 1 ground km = 1 offset km.
- **P8:** overcast vs clear. [M] Coverage 3 darkens the scene and removes hard sun shadows. [M] Patchy shadows at coverage ~1 (retest tq180-p8b, Deck, NYC, 900 m up, offsets 0/50/100 km vs clear): no km-scale light/dark patches, luma std equal to clear (18.7 vs 19.1, 23.6 vs 22.9), nothing changes with offset; so the dimming is a global sun-light scale tied to coverage, not shadow from the cloud map. Caveats: low December sun, streaming not confirmed idle.
- **Still open:** P5, patchy ground shadows (P8 retest), cross-GPU and Windows determinism of a seed, Windows images (Windows probes were numeric only), BasicClouds/DDS dome.
