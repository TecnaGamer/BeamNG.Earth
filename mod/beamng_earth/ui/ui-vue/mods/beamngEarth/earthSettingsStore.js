// BeamNG.Earth's settings: the schema, the presets and the state shared by the settings pages (the pause menu's
// BeamNG.Earth tab: EarthSettingsPage.vue per page, EarthSettingsSide.vue beside them; and the full page
// EarthSettings.vue, a route of its own for the main menu). One state for all of them (this module is loaded once):
// the setting pointed at in a page shows its help in the side card. Lua side: lua/ge/extensions/beamngEarth/settings.lua.
import { ref, computed } from "vue"
import { restartView } from "./earthRestart.js"
import { consentNeeded, pendingActive } from "./airConsentView.js"

// The settings the world server reads only when it starts (server/srvrestart.py): the page offers "Restart world server"
// once one of them differs from the value the server started with (earthRestart.js)
const RESTART_NOTE = "Takes effect when the world server restarts: use Restart world server at the top of the page (the game stays open), or start BeamNG.Earth again."
// Mirrors lua/ge/extensions/beamngEarth/settings.lua SCHEMA (the Lua side validates and clamps). Sections down the
// left; Graphics first (the quality presets: settings.lua PRESETS).
export const settingsSchema = [
  {
    name: "Graphics",
    presets: true,
    intro: "Pick a preset, then fine-tune the settings below if you like. Each change applies at once (the ground photo resolution at the next level load).",
    items: [
      { id: "terrainDetail", type: "select", default: "normal", name: "Terrain detail", desc: "How detailed the distant ground is: how far out each finer level of the land's shape reaches, out to the horizon. Low: coarser hills sooner (fewer pieces to build and draw: about 20 % less). High, Ultra and Extreme: sharper mountains and coastlines far away; Extreme builds about twice as many pieces of distant ground, so new places take longer to fill in. Applies at once.",
        options: [ { label: "Low", value: "low" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" }, { label: "Ultra", value: "ultra" }, { label: "Extreme", value: "extreme" } ] },
      { id: "lodPx", type: "float", min: 0, max: 8, step: 0.5, default: 0, name: "Terrain pixel error", desc: "Advanced. Picks the distant ground's detail by what your screen can show: the largest jump in pixels you allow when a piece of distant ground switches to a finer or coarser version (your resolution and field of view count). 0: off, Terrain detail alone decides (the default). 1-2: switches you hardly notice, finer ground where it is rough (mountains, cliffs) and coarser where it is flat, so flat land needs fewer pieces. Higher: fewer pieces, more visible switching. Applies at once." },
      { id: "groundPhoto", type: "select", default: "2048", name: "Ground photo", desc: "The sharpness of the aerial photo and the painted roads on the ground around you (each 1 km square). 1024: 1 m a pixel, the lightest (handhelds). 2048: 0.5 m, the default. 4096: 0.25 m, the crispest road edges and markings in the ground, but each square takes 1-3 s longer to make on a fast PC (much longer on a handheld) and uses 4 times the video memory.",
        note: "Takes effect when the level next loads.",
        options: [ { label: "1024 (light)", value: "1024" }, { label: "2048 (default)", value: "2048" }, { label: "4096 (sharpest)", value: "4096" } ] },
      { id: "groundSource", type: "select", default: "generated", name: "Ground", desc: "Where the colour of the ground and the roofs comes from. Generated (the default): made from 10 m satellite colour and the map (land cover, fields, parks, pitches, squares, pools, paths, hedges, streams, tree heights, roads and buildings), with no 1 m aerial photos to download: places load faster, most where the photo servers are slow or have no photos, but the ground shows less real detail where the map has none (unmapped ponds, drives and yards, crop stripes), and roofs take their mapped or typical colours. Aerial photos: the real 1 m photos where a free source exists (each square waits for its photo downloads, so places load more slowly where the photo servers are slow). Places you visited before are built again once.",
        note: RESTART_NOTE,
        options: [ { label: "Generated (default)", value: "generated" }, { label: "Aerial photos", value: "photos" } ] },
      { id: "naturalCliffs", type: "bool", default: true, name: "Natural cliffs", desc: "Rock faces, outcrops and scattered rocks on steep terrain.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true },
      { id: "cliffRoadCuts", type: "bool", default: true, name: "Road-cut cliffs", desc: "Exposed rock faces and associated rocks where roads cut into hillsides.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true },
      { id: "cliffTextures", type: "select", default: "bundled", name: "Cliff textures", desc: "Bundled textures use less memory. Optional 4K textures add close-up detail and need an extra download. If unavailable, bundled textures are used.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true, options: [{ label: "Bundled", value: "bundled" }, { label: "4K (optional download)", value: "4k" }] },
      { id: "cliffDetail", type: "select", default: "normal", name: "Cliff detail", desc: "Low and Medium build simpler nearby cliffs. Higher settings keep detailed cliff shapes farther away. Texture sharpness stays the same. Graphics presets also set this choice.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true,
        options: [ { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" }, { label: "Extreme", value: "extreme" } ] },
      { id: "groundGrid", type: "select", default: "1", name: "Ground grid", desc: "How fine the ground you drive on is: the distance between the points of its shape. 1 m: the game's own maps' detail, sharp kerbs, banks and ditches. 2 m: the lighter ground of the Low and Medium presets: softer small bumps and road edges, a quarter of the data to load each time the ground moves with you (shorter hitches while driving, faster loading on handhelds).",
        note: RESTART_NOTE,
        options: [ { label: "1 m (default)", value: "1" }, { label: "2 m (lighter)", value: "2" } ] },
      { id: "terrainShadows", type: "bool", default: true, name: "Ground shadows", desc: "The sun's shadows of the ground around you (the drawn square you drive on): hills and ridges shade the slopes behind them, as the distant ground does, so there is no line in the mountains where the shadows stop. Off: no shadow redraw each time the ground moves with you (shorter hitches on handhelds). The Low and Medium presets turn it off." },
      { id: "trees", type: "select", default: "normal", name: "Tree density", desc: "How many trees and bushes are drawn at each distance. Lowest and Low: thinner forests (the most frame time saved in wooded places). Ultra and Extreme: denser forests far out (strong GPUs).",
        options: [ { label: "Lowest", value: "lowest" }, { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" }, { label: "Ultra", value: "ultra" }, { label: "Extreme", value: "extreme" } ] },
      { id: "treeDistance", type: "select", default: "normal", name: "Tree draw distance", desc: "How far out trees, rocks, poles and roadside props are drawn: about 1.3 km at Normal, 1 km at Near, 0.8 km at Nearest, 2.8 km at Max. Farther needs more memory and a stronger GPU, and the app builds more tree tiles around you.",
        options: [ { label: "Nearest", value: "nearest" }, { label: "Near", value: "near" }, { label: "Medium", value: "medium" }, { label: "Normal", value: "normal" }, { label: "Far", value: "far" }, { label: "Farther", value: "farther" }, { label: "Max", value: "max" } ] },
      { id: "buildingDistance", type: "select", default: "normal", name: "Building draw distance", desc: "How far out buildings and bridges are drawn: simple far buildings to about 1.6 km and the skyline's big buildings to about 4.8 km at Normal; Near 60 %, Far 150 %, Max twice as far. The buildings near you are always drawn in full.",
        options: [ { label: "Near", value: "near" }, { label: "Normal", value: "normal" }, { label: "Far", value: "far" }, { label: "Max", value: "max" } ] },
      { id: "objectDetail", type: "select", default: "game", name: "Object detail", desc: "How far out trees, buildings, props and cars keep their detailed models before switching to simpler ones, in BeamNG.Earth's world only. Game setting: the game's own Mesh Quality (Options, Graphics). Low to Extreme override it here (Ultra is the game's highest; Extreme 1.5 times more). Higher costs GPU time where much is in view.",
        options: [ { label: "Game setting", value: "game" }, { label: "Low", value: "low" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" }, { label: "Ultra", value: "ultra" }, { label: "Extreme", value: "extreme" } ] },
      { id: "grass", type: "select", virtual: true, default: "normal", name: "Grass and shrubs", desc: "3D grass and scrub near the car (the game's own Hirochi Raceway and West Coast USA plants). Off saves the most on handhelds. Without the optional grass patch (tools/gcpatch, Linux) the game regrows the grass in one slower frame each time the ground under the car moves; denser grass makes that frame longer.",
        options: [ { label: "Off", value: "off" }, { label: "Low", value: "low" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" } ] },
      { id: "grassDistance", type: "select", default: "normal", name: "Grass draw distance", desc: "How far out the 3D grass reaches (about 50-70 m at Normal; Near 70 %, Far 150 %). The same density over a larger area: Far draws about twice as many blades, and the regrow frame when the ground moves gets longer.", showIf: c => c.groundCover !== false,
        options: [ { label: "Near", value: "near" }, { label: "Normal", value: "normal" }, { label: "Far", value: "far" } ] },
      { id: "rocks", type: "bool", default: true, name: "Rocks", desc: "Rocks and boulders on bare, rocky and steep ground. Off removes them (and their collision)." },
      { id: "halfStreetLamps", type: "bool", default: false, name: "Every other procedural street lamp", desc: "Halves the active street light budget immediately. After a world server restart, generated lamp posts and distant halos are spaced twice as far apart. Individually mapped posts are kept.", note: RESTART_NOTE },
      { id: "streetLampBeam", type: "float", step: 5, default: 100, min: 50, max: 150, unit: "%", name: "Street lamp beam width", desc: "Widen the illuminated patch or focus it under each lamp. 100% uses the original fixture angles. Applies immediately." },
      { id: "streetLampBrightness", type: "float", step: 1, default: 100, min: 0, max: 100, unit: "%", name: "Street Lamp Brightness (%)", desc: "Illumination cast onto the ground by street lamps." },
      { id: "streetLampGlow", type: "float", step: 1, default: 100, min: 0, max: 100, unit: "%", name: "Street Lamp Glow (%)", desc: "Brightness of lamp lenses and distant halos." },
      { id: "powerPlants", type: "bool", default: true, name: "Power plants", desc: "Steam plumes over the real coal, nuclear, gas, oil, biomass and geothermal plants within about 25 miles, drifting with the live wind and growing in cold, damp air; red aviation lights on their towers and chimneys at night; and a generic plant (towers, chimneys, halls) where the map has the plant but none of its buildings. Based on devo343's Earth Power Plants. The mapped cooling towers and chimneys themselves are always drawn as real towers." },
      { id: "plumeDetail", type: "select", default: "high", name: "Steam plume detail", desc: "How many steam puffs the plumes move each frame (the quality presets set it: Low and Medium, the Steam Deck's, use Low). Low suits handhelds.", showIf: c => c.powerPlants === true,
        options: [ { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "High", value: "high" } ] },
      { id: "nightLights", type: "select", default: "normal", name: "Street lamp lights", desc: "How many street lamps near you cast real light on the road at night (the lamps further out still glow). Fewer: cheaper nights.",
        options: [ { label: "Few", value: "few" }, { label: "Normal", value: "normal" }, { label: "Many", value: "many" } ] },
      { id: "roadDetail", type: "select", default: "full", name: "Road surface detail", desc: "Wear on the roads from the game's own decals: Basic adds a concrete road's joints and grassy edges on country roads; Full also crack lines, repair patches, potholes on poor roads, oil spots in parking lots and fallen leaves under trees in the autumn. Drawn with the road itself (no extra objects); Off is lightest. Needs Roads.",
        options: [ { label: "Off", value: "off" }, { label: "Basic", value: "basic" }, { label: "Full", value: "full" } ] },
      { id: "distantTraffic", type: "bool", default: false, name: "Distant traffic lights", desc: "Moving headlights and taillights on distant roads at night. Follows game traffic unless Distant lights without traffic is on. Density follows the local time. Needs Roads." },
      { id: "distantTrafficWithoutTraffic", type: "bool", default: false, name: "Distant lights without traffic", desc: "Keep the distant headlights and taillights on at night even when game traffic is off. Needs Distant traffic lights and Roads.", showIf: c => c.distantTraffic === true },
      { id: "distantTrafficQuality", type: "select", default: "high", name: "Distant traffic quality", desc: "How many distant vehicles populate the surrounding roads. Lower levels reduce the number of lights and resource use. Turning and zooming preserve the same traffic.", showIf: c => c.distantTraffic === true,
        options: [ { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "High", value: "high" } ] },
      { id: "viewDistanceMode", type: "select", default: "horizon", name: "View distance", desc: "Real horizon (the default): the land reaches the true horizon. Fixed: the view ends at the distance below (cheaper on weak hardware).",
        options: [ { label: "Real horizon", value: "horizon" }, { label: "Fixed distance", value: "fixed" } ] },
      { id: "viewDistanceKm", type: "float", min: 1, max: 1000, step: 1, default: 100, name: "Fixed view distance (km)", desc: "How far you can see with a fixed view distance.", showIf: c => c.viewDistanceMode === "fixed" },
    ],
  },
  {
    name: "World",
    items: [
      { id: "skyMode", type: "select", default: "real", name: "Sun and stars", desc: "Real time: the sun, moon and stars follow the real clock and date where you are. Manual: use the game's own Time & Weather controls. Changing the time in the pause menu switches this to Manual by itself; choose Real time to go back.",
        note: "Changing the time in the pause menu switches this to Manual.",
        options: [ { label: "Real time", value: "real" }, { label: "Manual", value: "manual" } ] },
      { id: "clouds", type: "bool", default: true, name: "Clouds", desc: "A volumetric cloud layer that follows the ground under you." },
      { id: "realGravity", type: "bool", default: true, name: "Real gravity", desc: "Gravity as it really is where you are (it varies a little with latitude, height and the ground below). Off: the usual 9.81 m/s2." },
      { id: "lowFuelPrompt", type: "bool", default: true, name: "Low fuel prompt", desc: "When the fuel or charge drops below 15 %, a message names the nearest gas station (an EV charger for an electric car) and the key that routes the GPS there (Ctrl+Shift+Q, or Nearest station in the radial menu)." },
      { id: "roads", type: "bool", default: true, name: "Roads", desc: "Real roads, bridges and buildings near you from OpenStreetMap and Overture. Off: bare terrain only." },
      { id: "highwaySigns", type: "bool", default: true, name: "Highway signs", desc: "Exit and overhead destination signs, merge warnings and Interstate mile markers along US highways, and the German Autobahn signs at every exit and interchange, from the signs mapped in OpenStreetMap. Needs Roads." },
      { id: "models3dmr", type: "bool", default: true, name: "3D models from 3dmr.eu", desc: "Landmarks such as the Eiffel Tower or the Dragon Bridge in Da Nang as real 3D models from the open library 3dmr.eu, downloaded when you first drive near them. Off: the usual generated buildings and bridges there. Your own models (local_models.json) stay.",
        note: RESTART_NOTE },
      { id: "directionSigns", type: "bool", default: true, name: "Direction signs", desc: "Blue or green direction boards before junctions with the road numbers, the places ahead and their distances (cities also in English), from the road network and Overture's places. Needs Roads and Highway signs." },
      { id: "germanJunctionSigns", type: "bool", default: false, name: "German junction signs", desc: "In Germany: German right-of-way signs and road markings at junctions, 30-zone signs, and traffic that gives way accordingly." },
      { id: "softDrag", type: "bool", default: false, name: "Soft slow-down when the world is behind", desc: "Experimental. When the ground ahead is still loading at high speed, the car loses a little speed (at most about 4 % a second, ramped in smoothly) instead of being stopped at the edge. The stop stays as the last resort." },
      { id: "deckGuard", type: "bool", default: true, name: "Slow down before bridges still loading", desc: "When a bridge ahead has not loaded yet (its road piece comes after the ground under it), the car slows down smoothly and stops short of it until it has, instead of driving into the gap; held there as the last resort, and set back on the road if it went over anyway. Also in BeamMP (only your own car). Nothing happens while the bridges load in time." },
      { id: "rumbleStrips", type: "bool", default: true, name: "Rumble strip sound", desc: "Plays a brief rumble when your car drifts onto a likely lane-departure strip on selected Australian, New Zealand and US highway types. Internal lane dividers are ignored. Corridor coverage is approximate because these strips are not mapped consistently." },
      { id: "townSigns", type: "bool", default: true, name: "Town signs", desc: "Each country's own town entry and exit signs where a road enters a town (in Germany the yellow Ortstafeln, where OpenStreetMap has them mapped), from the road network, the land cover and Overture's places. Needs Roads." },
      { id: "adaptiveTraffic", type: "bool", default: false, name: "Adaptive traffic amount", desc: "Experimental. The traffic amount follows the place: up to your full amount in cities, fewer cars in the suburbs and the country, from the nearby road network and the nearest town (changed one car every few seconds while you drive, at once after a teleport). Never more than the traffic amount you chose. Off: always your amount." },
      { id: "stationBuses", type: "bool", default: true, name: "Buses at bus stations", desc: "One parked city bus at the bus station nearest you while traffic is on. Spawning it can pause the game for about a second on slower PCs; turn it off to never spawn one. Applies within a few seconds." },
      { id: "autodriveObstacles", type: "bool", default: false, name: "Autodrive obstacle avoidance", desc: "Experimental. Autodrive checks for static obstacles ahead, brakes and tries clear lanes in your direction. The extra road sensing uses CPU time and may lower the frame rate, most at higher speeds. Off: normal AI driving. Braking for traffic lights works either way." },
      { id: "autodriveOncomingPass", type: "bool", default: false, name: "Autodrive opposing-lane passing", desc: "Experimental. With obstacle avoidance on, Autodrive may pass an obstruction through a clear opposing lane. Road markings are not checked, so it can cross solid lines. The extra visibility and traffic checks use CPU time while a pass is judged." },
      { id: "rebaseDistance", type: "float", min: 2000, max: 16000, step: 100, default: 15000, name: "Rebase distance (m)", desc: "Advanced. How far you drive before the world quietly moves back under you (keeps the physics precise). 15 km keeps precision at about 1 mm." },
    ],
  },
  {
    // the weather (lua/ge/extensions/beamngEarth/weather.lua; the weather plan 2026-11-24, phase A): Real, a preset or
    // Off, and how it looks; also in the radial menu (Weather)
    name: "Weather",
    intro: "Real weather where you are, a weather of your choice, or Off. Also in the radial menu: Weather. In multiplayer the server can set the weather for everyone; Show rain and snow and Rain visibility stay yours.",
    items: [
      { id: "weatherNow", type: "info", name: "Now", desc: "The weather shown now and where it comes from: real, your preset, the server's (multiplayer) or off." },
      { id: "weatherMode", type: "select", default: "real", name: "Weather", desc: "Real weather: clouds, fog, wind, rain, snow and temperature follow the real weather where you are (Open-Meteo, every 10 minutes). Preset: the weather you pick below, the same for everyone who picks it. Off: the game's own Time & Weather controls, no rain or snow from BeamNG.Earth. Changing the weather in the pause menu (or another weather mod) switches this to Off by itself; choose Real weather or Preset to go back.",
        note: "Changing the weather in the pause menu switches this to Off.",
        options: [ { label: "Real weather", value: "real" }, { label: "Preset", value: "preset" }, { label: "Off (game controls)", value: "manual" } ] },
      { id: "weatherPreset", type: "select", default: "rain", name: "Preset", desc: "The weather to show with Weather set to Preset. Rain, snow, fog and wind as named; Thunderstorm is heavy rain with strong gusts, lightning and thunder; Sleet is rain and wet snow together; Freezing rain falls as rain below 0 C.", showIf: c => c.weatherMode === "preset",
        options: [ { label: "Clear", value: "clear" }, { label: "Few clouds", value: "fewclouds" }, { label: "Cloudy", value: "cloudy" }, { label: "Overcast", value: "overcast" }, { label: "Drizzle", value: "drizzle" }, { label: "Rain", value: "rain" }, { label: "Heavy rain", value: "heavyrain" }, { label: "Thunderstorm", value: "storm" }, { label: "Fog", value: "fog" }, { label: "Light snow", value: "lightsnow" }, { label: "Snow", value: "snow" }, { label: "Blizzard", value: "blizzard" }, { label: "Sleet", value: "sleet" }, { label: "Freezing rain", value: "freezingrain" }, { label: "Hail shower", value: "hail" } ] },
      { id: "weatherIntensity", type: "float", min: 0, max: 1.5, step: 0.05, default: 1, name: "Intensity", desc: "How strong the weather is, for the real weather and the presets: rain and snow, wind and fog scale with it. 1: as it is. 0: no rain, snow or wind and clear air (the clouds stay). Up to 1.5 for more.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherPrecip", type: "bool", default: true, name: "Show rain and snow", desc: "The falling rain and snow around you. Off: none drawn (the weather itself, its fog and wind, stays). Rain and snow always stop in tunnels, parking structures and under bridges." },
      { id: "rainVisibility", type: "float", min: 0.5, max: 2.5, step: 0.1, default: 1.3, name: "Rain visibility", desc: "How many raindrops and snowflakes are drawn for the same rain. Real light rain is hard to see; 1.3 (the default) shows a little more than real. Higher costs a little frame time." },
      { id: "weatherStreaks", type: "bool", default: false, name: "Rain streaks", desc: "Extra streaks of falling rain around you, lit by the sun, headlights and street lamps. Real rain hardly shows as streaks by day, so this is off by default; it costs some frame time on slower PCs and the Steam Deck. Off: the near drops only.", showIf: c => c.weatherMode !== "manual" && c.weatherPrecip !== false },
      { id: "weatherStormLight", type: "bool", default: true, name: "Storm light", desc: "Under a thick cloud deck, in rain and in thunderstorms the day gets darker and the sun loses its shadows, as it really does. Off: the light of a clear day under any weather.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherLightning", type: "bool", default: true, name: "Lightning and thunder", desc: "Lightning flashes and bolts in thunderstorms (the real ones where the weather data has them, and the Thunderstorm and Hail presets), with the thunder after the flash by the distance (about 5 seconds per mile). In multiplayer everyone with the same weather sees the same strikes.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherSoundSource", type: "select", default: "prerecorded", name: "Weather sounds", desc: "Pre-recorded: the rain and thunder sound files in the mod. Live: the BeamNG.Earth app makes the thunder as you hear it (a different thunder for every strike) and plays it through your default audio device at the game's volume; the rain stays the pre-recorded loops for now. If the live sound fails or stops, the pre-recorded sounds come back by themselves; the line below says which plays.",
        showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Pre-recorded (default)", value: "prerecorded" }, { label: "Live", value: "live" } ] },
      { id: "weatherThunderSound", type: "select", default: "generated", name: "Thunder sound", desc: "Generated: thunder made by BeamNG.Earth's own physical model of a lightning channel. Recorded: thunder layered from real field recordings (CC0, credited in CREDITS.md), a different mix for every strike. Both work with pre-recorded and live weather sounds.", showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Generated (default)", value: "generated" }, { label: "Recorded", value: "recorded" } ] },
      { id: "weatherRainSound", type: "select", default: "generated", name: "Rain sound", desc: "Generated: rain made by BeamNG.Earth's own physical model of drops. Recorded: real rain field recordings (CC0, credited in CREDITS.md), cleaned and mixed into light, medium and heavy rain, on the car roof and under shelter. Both work with pre-recorded and live weather sounds.", showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Generated (default)", value: "generated" }, { label: "Recorded", value: "recorded" } ] },
      { id: "weatherWindSound", type: "select", default: "generated", name: "Wind sound", desc: "Generated: wind made by BeamNG.Earth's own model (gusts, rumble, whistling off wires and edges, trees roaring in a gale). Recorded: real wind field recordings (CC0, credited in CREDITS.md), screened for birds, traffic and voices. Both play at the same loudness, with pre-recorded and live weather sounds.", showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Generated (default)", value: "generated" }, { label: "Recorded", value: "recorded" } ] },
      { id: "weatherSoundNow", type: "info", name: "Weather sounds now", desc: "Which weather sounds play now, and why the pre-recorded ones play when Live is chosen.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherWetLook", type: "bool", default: true, name: "Wet look", desc: "City streets, sidewalks, markings, bridges and buildings look darker and glossier while it rains and for a while after, drying slowly (with the winter road conditions on: the road condition). City streets change as new ground loads around you.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherWetGrip", type: "bool", default: true, name: "Wet road grip", desc: "Roads lose grip in the rain shown, as real wet roads do: a little when damp, more when wet, and they stay slippery while they dry. At speed, standing water in the puddles and the water on the road in heavy rain can make the tyres aquaplane (from about 60 mph in deep water). Traffic drives a little more carefully on wet roads. Off: the roads keep their dry grip in any weather, the server's rain history (Experimental, Wet roads (server)) included; Winter's snow, slush, frost and ice still apply. With a preset or Off above, only the weather shown wets the roads.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherPuddleLook", type: "bool", default: true, name: "New puddle look", desc: "Experimental, on by default and still being tested. Puddles look like still water mirroring the grey sky (dark at night), the wet streets reflect an overcast sky instead of a sunny one, and the puddles fill by how much it has rained: a drizzle only wets the road, an hour of heavy rain fills them, and the deep ones last for hours after. The roads' wetness and grip follow the same water. In multiplayer with the host's real weather everyone sees the same puddles. No water film in tunnels and under bridges. With New puddles (server) under Experimental (off by default), puddles also start from the real rain of the last day.", showIf: c => c.weatherMode !== "manual" },
      { id: "weatherChange", type: "select", default: "60", name: "Changes take", desc: "How long the weather takes to change to a new state: a new real report, another preset or intensity. Instant: at once.", showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Instant", value: "0" }, { label: "30 seconds", value: "30" }, { label: "1 minute (default)", value: "60" }, { label: "2 minutes", value: "120" } ] },
      { id: "realClouds", type: "bool", default: true, name: "Real clouds", desc: "With Real weather: the real cloud cover. Off: clear skies, the rest of the real weather stays.", showIf: c => c.weatherMode === "real" },
      { id: "realFog", type: "bool", default: true, name: "Real fog", desc: "With Real weather: the real visibility (fog, haze, mist). Off: clear air; rain and snow still thicken the air a little.", showIf: c => c.weatherMode === "real" },
      { id: "realWind", type: "bool", default: true, name: "Real wind", desc: "With Real weather: the real wind and its gusts, which push the cars too. Off: calm.", showIf: c => c.weatherMode === "real" },
      { id: "realPrecip", type: "bool", default: true, name: "Real rain and snow", desc: "With Real weather: the real rain, snow and hail. Off: dry.", showIf: c => c.weatherMode === "real" },
      { id: "fogLimit", type: "select", default: "0", name: "Thickest fog", desc: "Limits how thick the fog can get, for the real weather and the presets: the shortest distance you can always see. Real: as thick as it really is.", showIf: c => c.weatherMode !== "manual",
        options: [ { label: "Real", value: "0" }, { label: "650 ft (200 m)", value: "200" }, { label: "1/3 mile (500 m)", value: "500" }, { label: "1 mile (1.6 km)", value: "1600" } ] },
    ],
  },
  {
    // the live air traffic (lua/ge/extensions/beamngEarth/airtraffic.lua, server/airtraffic.py): devo343's Live Air
    // Traffic add-on built in. Off by default; turning it on asks first (consent: what is sent and to whom)
    name: "Air traffic",
    intro: "Real aircraft in the sky around you, from live ADS-B data: models with liveries and lights, contrails, sounds and labels, and the aircraft on the maps. Based on devo343's Live Air Traffic add-on. Off by default.",
    items: [
      { id: "airTrafficNow", type: "info", name: "Now", desc: "What the live air traffic is doing: off, waiting for data, or how many aircraft and from which source." },
      { id: "airTraffic", type: "bool", default: false, name: "Live air traffic", consent: true,
        desc: "Shows the real aircraft around you while you are in the world. To find them, BeamNG.Earth sends your approximate area (a point on a grid about 17 miles / 28 km wide, never your exact position) about every 15 seconds to adsb.lol, or to airplanes.live or adsb.fi when adsb.lol is busy. Nothing is sent while this is off. Keys: Ctrl+Alt+A on / off, Ctrl+Alt+K labels, Ctrl+Alt+C contrails, Ctrl+Alt+I what is that plane, Ctrl+Alt+S sounds, Ctrl+Alt+F follow." },
      { id: "airTrafficRoutes", type: "bool", default: false, name: "Flight routes", showIf: c => c.airTraffic === true,
        desc: "Where each airline flight is going (for example ATL > JFK) in the labels and the map. Sends the flight numbers of the aircraft around you (not your position) to adsbdb.com, at most one every 2 seconds. Routes are kept in memory only, never saved." },
      { id: "airTrafficRangeNm", type: "float", min: 10, max: 150, step: 5, default: 60, name: "Search radius (NM)", showIf: c => c.airTraffic === true,
        desc: "How far around you aircraft are shown, in nautical miles (60 NM is about 69 miles / 111 km)." },
      { id: "airTrafficLabels", type: "select", default: "off", name: "Labels", showIf: c => c.airTraffic === true,
        desc: "Off by default. The text over the nearest few aircraft and the one you look at (never parked ones): full (flight, type, altitude, speed, route), the flight number only, or the aircraft type only. Ctrl+Alt+K turns them on and cycles them.",
        options: [ { label: "Full", value: "full" }, { label: "Flight number", value: "flight" }, { label: "Aircraft type", value: "type" }, { label: "Off", value: "off" } ] },
      { id: "airTrafficContrails", type: "bool", default: true, name: "Contrails", showIf: c => c.airTraffic === true,
        desc: "Contrails behind jets above the level where their exhaust freezes, worked out from the real weather's temperature and pressure; they last longer when the air up there is humid (high cloud about). Hidden behind the cloud deck. The graphics preset sets how many are drawn." },
      { id: "airTrafficSounds", type: "bool", default: true, name: "Aircraft sounds", showIf: c => c.airTraffic === true,
        desc: "Engine sounds of the aircraft near enough to hear, delayed by the speed of sound, with Doppler. Synthesised by devo343's add-on; the close-up jet sound is from Pixabay." },
      { id: "airTrafficVolume", type: "float", min: 0, max: 200, step: 5, default: 100, name: "Sound volume (%)", showIf: c => c.airTraffic === true && c.airTrafficSounds !== false,
        desc: "The aircraft sounds' volume." },
      { id: "airTrafficGround", type: "bool", default: true, name: "Aircraft on the ground", showIf: c => c.airTraffic === true,
        desc: "Parked and taxiing aircraft at airports." },
      { id: "airTrafficSizeBoost", type: "bool", default: true, name: "Enlarge distant aircraft", showIf: c => c.airTraffic === true,
        desc: "Far-away aircraft drawn up to 2.5 times larger so they read as aircraft rather than specks." },
      { id: "airTrafficMaxModels", type: "float", min: 0, max: 100, step: 1, default: 0, name: "Most aircraft models", showIf: c => c.airTraffic === true,
        desc: "The most 3D aircraft at once, nearest first. 0: by the graphics preset (12 on Low, 20 on Medium, 40 on High, 60 on Ultra)." },
      { id: "airTrafficMap", type: "bool", default: true, name: "Aircraft on the maps", showIf: c => c.airTraffic === true,
        desc: "The aircraft on the 2D and 3D maps. Click one to set the GPS to where it is." },
      { id: "airTrafficCredit", type: "text", name: "Data", desc: "The sources of the aircraft data (CREDITS.md)." },
    ],
  },
  {
    // the BNE_* build switches a player may turn on (server/experimental.py FEATURES: the launcher starts the server
    // with them; settings.lua SCHEMA); off by default but for settings.lua M.DEFAULT_ON (experimental.DEFAULT_ON_SINCE)
    name: "Experimental",
    intro: "Features still being tested. Most are off by default; the ones marked on by default are on unless you turn them off here. Each takes effect when the world server restarts (the Restart world server button at the top of the page; the game stays open). Changing a switch from its default can make BeamNG.Earth build some places itself (the prebuilt shared world data is made for the default settings) and build places you visited again, so first visits may load more slowly.",
    items: [
      { id: "roadSigns", type: "bool", default: true, name: "Road signs", desc: "On by default and still being tested: turn it off here if it looks wrong. Ordinary signs where the road data implies them: no entry, dead end, crossings, bends, roundabouts, give way and stop, tunnels, bus stops, in Ukraine, Czechia, Poland and Germany. Needs Roads. Turning it off applies at once.",
        note: RESTART_NOTE },
      { id: "expNlRoadSigns", type: "bool", default: false, name: "Dutch road signs", desc: "Experimental. A first set of the Netherlands' own road signs, drawn by the Road signs above. Needs Road signs.",
        note: RESTART_NOTE, showIf: c => parentOn(c, "roadSigns") },
      { id: "expRoadRevamp", type: "bool", default: false, name: "Revamped roads", desc: "Experimental Preview, off by default: the road revamp is still in progress and some places may look worse than with it off. It switches on the road revamp's parts below; Road surface overlay and New sidewalks have their own switches and are not included. Lane and width changes aim to follow what the road's speed needs; bridge decks aim to curve over crests and dips to suit their speed; footbridges should not block the road below; abandoned and disused railways should mostly not cross roads (worn heritage lines are still cut at motorways, and abandoned lines at trunk roads); racetracks aim to keep their surface, with any tunnel dug under the track and no street poles or lamps along it; at level crossings the track should run up to the crossing panel, with no buffer stops where a siding is cut at a road and no station platform worked out across a road; tracks beside a road up a hillside should not be buried in a raised bank. It also turns on: wide, rounded cut and fill slopes like the stock maps (with rocks on steep rural cuts), bridge decks that aim to follow the road's curve and bank, and highways built as one continuous road surface, where lanes widen and narrow smoothly, exits split off at their real gore, and bridge decks follow the same surface, aiming to avoid overlapping slabs or parapets across lanes. Places you visited before are built again once.",
        note: RESTART_NOTE },
      { id: "expSurfaceOverlay", type: "bool", default: false, name: "Road surface overlay", desc: "Experimental, still being fixed. A second surface layer on roads: patches, wear and blended edges, with markings lying just above the asphalt. In some cities it can sit below the ground. Places you visited before are built again once." ,
        note: RESTART_NOTE },
      { id: "expNewSidewalks", type: "bool", default: false, name: "New sidewalks", desc: "Experimental, still being fixed. Town sidewalks as one joined surface per block: kerbs that meet at corners, raised brick and paved plazas where the map says so, sidewalks reaching the buildings. Some kerbs can still have small steps. Places you visited before are built again once." ,
        note: RESTART_NOTE },
      { id: "expEuScenery", type: "bool", default: false, name: "French and European road scenery", desc: "Experimental. Across Europe: each country's own steel guardrails (also along motorway edges where none is mapped), sign faces, bus stops and street edges (kerbs and pavements). In France also: French road markings and edge paint on country roads, bend and traffic signs, speed cameras, utility poles and regional house styles (untyped small buildings in housing areas become houses). Partly estimated where the map has no data.",
        note: RESTART_NOTE },
      { id: "standalonePaths", type: "bool", default: false, name: "Standalone paths and residential driveways", desc: "Draw mapped promenades, footpaths and cycle paths away from roadside sidewalks. Fill in short driveways at houses where access can be inferred.",
        note: RESTART_NOTE },
      { id: "expDropRails", type: "bool", default: true, name: "Guard rails at drops", desc: "On by default and still being tested: turn it off here if it looks wrong. Should add steel guard rails where the ground falls away beside paved country roads (high embankments, cliffs, the valley side of mountain roads) and none is mapped. Some drops may be missed.",
        note: RESTART_NOTE },
      { id: "osmPedestrianLighting", type: "bool", default: false, name: "OSM Pedestrian and Recreational Lighting", desc: "Place lamps along explicitly lit walking and cycling routes and around mapped public areas with lit=yes.", note: RESTART_NOTE },
      { id: "strictOsmLighting", type: "bool", default: false, name: "Strict OSM Lighting", desc: "Require explicit lighting tags for generated road lamps. Individually mapped lamps remain visible.", note: RESTART_NOTE },
      { id: "expEntranceFlares", type: "bool", default: false, name: "Widened entrances", desc: "Experimental. Driveways and service roads widen where they meet the street, as real entrances and parking lot mouths do.",
        note: RESTART_NOTE },
      { id: "expPriorityStops", type: "bool", default: false, name: "Right of way by road class", desc: "Experimental. At junctions without traffic lights or mapped signs, the bigger road goes through and the smaller roads get stop signs, stop lines and AI traffic that stops. Puts stops at many more junctions, in the country too.",
        note: RESTART_NOTE },
      { id: "expRoadBumps", type: "bool", default: false, name: "Bumpy road surfaces", desc: "Experimental. Real roads are not perfectly smooth: gentle waves, dips, patches and a little side-to-side wobble, with road condition changing in sections (some stretches poor, some fresh). The same bumps on every visit.",
        note: RESTART_NOTE },
      { id: "expRoughDirt", type: "bool", default: false, name: "Rough dirt roads", desc: "Experimental. Minor dirt roads get potholes and worn, leaning surfaces for a rally feel. Can feel like a motocross track at speed.",
        note: RESTART_NOTE },
      { id: "expWearStrips", type: "bool", default: false, name: "Tyre polish, crack networks and manholes", desc: "Experimental. Extra road wear decals: polished tyre tracks, sealed and alligator crack networks across the lanes and manhole covers. They can look too bright for now. Needs Road surface detail at Full.",
        note: RESTART_NOTE },
      { id: "expGradeGuard", type: "bool", default: false, name: "Road steepness limit", desc: "Experimental. Caps how steep each class of road may be (unless the ground itself is that steep), smoothing out spikes the elevation data puts in roads. Changes the height of every road.",
        note: RESTART_NOTE },
      { id: "expTerrainBumps", type: "bool", default: false, name: "Rougher land off the roads", desc: "Experimental. Small bumps in the open land away from the roads, so fields and verges are not perfectly smooth. Costs some world building time.",
        note: RESTART_NOTE },
      { id: "expRoadFollow", type: "bool", default: false, name: "Roads follow the land", desc: "Experimental. Roads keep more of the real hills and dips in the ground under them instead of being smoothed flat. Best where the elevation comes from lidar (most of the US and much of Europe); on the coarse global elevation roads get bumpier. Motorways and trunk roads are unchanged.",
        note: RESTART_NOTE },
      { id: "expCliffWalls", type: "bool", default: true, name: "Rock faces in deep road cuts", desc: "On by default and still being tested: turn it off here if it looks wrong. Where a country road runs through a deep cutting, the sides should become rock faces instead of dry-stone walls.",
        note: RESTART_NOTE },
      { id: "expTunnelLids", type: "bool", default: false, name: "Ground over shallow tunnels", desc: "Experimental. Puts back the ground or deck the elevation data leaves out over short tunnels under a road (cut-and-cover underpasses), so the road on top does not dip into a pit. Costs some world building time.",
        note: RESTART_NOTE },
      { id: "expSubseaTunnels", type: "bool", default: false, name: "More undersea tunnels", desc: "Experimental. Builds undersea tunnel tubes the usual rules leave out because their ends do not fit the ground exactly.",
        note: RESTART_NOTE },
      { id: "expAiTunnels", type: "bool", default: false, name: "Traffic through tunnels", desc: "Experimental. AI traffic drives through the tunnels that are built (off: tunnel stretches are left out of the AI's roads). Some tunnel entrances are narrower than the roads leading in, and AI cars may hit their walls.",
        note: RESTART_NOTE },
      { id: "expRailCollide", type: "bool", default: false, name: "Solid railway rails", desc: "Experimental. The rails themselves are solid, so a car on train wheels (or a train) rides on the railheads. Off: cars drive on the ballast under the rails, which is lighter for the physics on rail-heavy tiles.",
        note: RESTART_NOTE },
      { id: "expCatenary", type: "bool", default: false, name: "Overhead railway wires", desc: "Experimental. Masts and overhead wires along electrified railway lines (at their mapped places where they are mapped).",
        note: RESTART_NOTE },
      { id: "expRailCrossings", type: "bool", default: false, name: "Grouped level crossings", desc: "Experimental. A level crossing over several tracks gets one set of signals at each approach, and gates where the crossing is a big one, instead of a set before every track.",
        note: RESTART_NOTE },
      { id: "expRailTunnels", type: "bool", default: false, name: "Railway tunnels", desc: "Experimental. Railway lines mapped in tunnels are built as tunnels through the ground.",
        note: RESTART_NOTE },
      { id: "expRailCurves", type: "bool", default: false, name: "Rounded railway curves", desc: "Experimental. Railway lines follow smooth curves instead of the map's corners. Costs some world building time in big rail yards.",
        note: RESTART_NOTE },
      { id: "expWatertight", type: "bool", default: false, name: "Closed 3D models", desc: "Experimental. Every road, bridge and building piece is built as a closed solid (sides, ends and a sunk bottom), so a piece slightly out of place shows no see-through hole. Up to about a third more triangles to draw.",
        note: RESTART_NOTE },
      { id: "expCanadaLidar", type: "bool", default: false, name: "Detailed Canadian lidar", desc: "Experimental. In Canada, the national lidar terrain (HRDEM) at full detail near you, and British Columbia's own 1 m lidar where it was flown. Sharper ground, but many more downloads: first visits there take much longer.",
        note: RESTART_NOTE },
      { id: "expStaleRevisit", type: "bool", default: false, name: "Show the older world while rebuilding", desc: "Experimental. After an update, places you visited before show the previous version's roads, trees, signs and ground photos while the new version builds them, instead of loading as a first visit.",
        note: RESTART_NOTE },
      { id: "expWinter", type: "bool", default: true, name: "Winter", desc: "Experimental, on by default and still being tested (switch it off here if it looks wrong): some places may show too little or too much snow. Snow and ice from the real weather. Roads get slippery with snow, slush, frost or ice: grip follows the snow on the ground and the road's class (main roads are cleared and salted first, bridges freeze first); the road's condition shows in the status bar. Snow lies on the ground near and far, cut by the real terrain: lower on slopes facing away from the sun, none on cliffs, evergreen forests dark and bare ones brown, rivers open and lakes frozen after a cold spell, snow that has lingered where the real weather left it and mapped glaciers and ice; the 3D grass thins under snow and deep snow gets its own ground texture. Broadleaf trees go bare tree by tree through late autumn (some oaks and young beeches keep their dead brown leaves), near and far; evergreens stay green. Streets look their winter state by class: main roads plowed to wet black lanes with slush at the edges, side streets packed white with wheel tracks, markings fading under snow, snowbanks along plowed roads, sidewalks shovelled or trampled, white bridge decks. Not yet: snowy roofs and snow on trees",
        note: RESTART_NOTE },
      { id: "expWetRoads", type: "bool", default: true, name: "Wet roads (server)", desc: "Experimental, on by default and still being tested. The world server keeps the roads wet for hours after real rain as they dry: tyre spray, and less grip while Weather is Real weather and Wet road grip (Weather page) is on (included in Winter).",
        note: RESTART_NOTE },
      { id: "expPuddlesV2", type: "bool", default: false, name: "New puddles (server)", desc: "Experimental. The world server sends the last day of real rain with the weather, so New puddle look (Weather page) starts with the puddles a wet morning left. Later versions add new puddle shapes and water along the kerbs. Places you visited are built again once with it.",
        note: RESTART_NOTE },
      { id: "expLeafCycle", type: "bool", default: true, name: "Leaf cycle", desc: "Experimental, on by default and still being tested. Broadleaf trees follow the real date at the place: in autumn they colour and lose their leaves over several weeks, one tree at a time, and in spring they leaf out the same way. The dates follow the latitude, the height and the climate. Needs Winter.",
        note: RESTART_NOTE, showIf: c => parentOn(c, "expWinter") },  // (Winter off: not in effect, hidden; the choice kept)
      { id: "expLocalSnow", type: "bool", default: true, name: "Local snow", desc: "Experimental, on by default and still being tested, needs Winter. The snow on the ground is worked out for every area round you by height and slope, from that area's own weather and the satellites' snow maps (NOAA IMS): white only where it really snowed or snow still lies, mountains white above their real snowline, valleys and mild places bare. Uses more weather downloads while it is on.",
        note: RESTART_NOTE, showIf: c => parentOn(c, "expWinter") },  // (Winter off: not in effect, hidden; the choice kept)
      { id: "expLocalRoadState", type: "bool", default: true, name: "Local road state", desc: "Experimental, on by default and still being tested, needs Winter. The snow on the road markings, sidewalks, bridge decks and snowbanks is worked out for every stretch of road round you by its own height and slope, so a mountain road can be white above the snowline and bare below it. Changes roll through the area a little at a time instead of the whole map at once.",
        note: RESTART_NOTE, showIf: c => parentOn(c, "expWinter") },  // (Winter off: not in effect, hidden; the choice kept)
    ],
  },
  {
    name: "Interface",
    items: [
      { id: "runtimeProfiler", type: "bool", default: false, name: "Detailed performance profiler", desc: "Continuously collects live frame, worker and network/disk feedback in a resizable window. Closing the window leaves a compact status panel; freezing only holds the display. Choose Essential for basic measurements or Full for detailed traces. Off stops collection." },
      { id: "profilerMode", type: "select", default: "essential", name: "Profiler mode", desc: "Essential keeps frame times, CPU/GPU totals, basic service traffic, average latency and disk space. Full adds detailed steps, worker traces, latency distributions and process I/O sampling.", options: [ { label: "Essential", value: "essential" }, { label: "Full", value: "full" } ] },
      { id: "statusBar", type: "bool", default: true, name: "Status bar", desc: "The bar at the top of the screen: the street and town you are in, loading progress and the frame rate." },
      { id: "placeNamesOnline", type: "bool", default: true, name: "Place names", desc: "Town, state and country names in the status bar, from map data the app downloads once per region (Overture Maps). Your position is not sent anywhere." },
      { id: "telemetry", type: "bool", default: true, name: "Anonymous usage statistics", desc: "The main switch for the anonymous reports the app sends every 5 minutes: a random install id, the app version and system, whether the game and BeamMP are running. No names, accounts, positions or places; the country is looked up from your connection and the address is not kept. It shows how many people play (earth.tgforever.net/players). Off: nothing at all is sent, whatever the two switches below say. Every field and why: TELEMETRY.md in the BeamNG.Earth folder and on GitHub." },
      { id: "telemetryPerf", type: "bool", default: true, name: "Performance data", desc: "Part of the anonymous reports: frame rate and hitches, how fast the world is built, the CPU / GPU model and the game and BeamNG.Earth settings, the kind of area you drive in (city, rural, ...) instead of where, and error codes. It shows what makes the game slow or crash on real players' machines.", showIf: c => c.telemetry !== false },
      { id: "telemetryNet", type: "bool", default: true, name: "Network load", desc: "Part of the anonymous reports: how many requests went to each map-data service, so we can slow down or cache before a free service is overloaded.", showIf: c => c.telemetry !== false },
      { id: "mapPause", type: "bool", default: true, name: "Pause the game while the map is open", desc: "The 2D map pauses the game while it is open and lets it run again when you close it, like the game's own map. Never paused in a BeamMP session (it would stop every car on your screen)." },
      { id: "mapStyle", type: "select", default: "2d", name: "Map style", desc: "What the map key (M) and the pause menu's Map open. 2D: the flat world map. 3D: the camera flies up from your car and you look around the real world like a map app (move with WASD or the left stick, turn and tilt with the mouse or the right stick, zoom with the wheel); the map key again flies back down to the car. The 3D map is experimental. The map key opens the style you switched to last.", options: [ { label: "2D", value: "2d" }, { label: "3D (experimental)", value: "3d" } ] },
      { id: "routeAvoidHighways", type: "bool", default: false, name: "GPS: avoid highways", desc: "The GPS plans routes without motorways when it can (country roads); a route only a motorway reaches uses it anyway, and the map says so. Also a button on the map's GPS box. Plans the route again when changed." },
      { id: "hudVisible", type: "bool", default: false, name: "Status window", desc: "The compact BeamNG.Earth status window (connection, location, loading, quick buttons). Also whether it opens at level start." },
      { id: "dashboardSatellite", type: "bool", default: true, name: "Satellite map on dashboards", desc: "BeamNG.Earth's satellite map on vehicles with dashboard screens. Off: the stock dashboard page." },
      { id: "creditsVisible", type: "bool", default: true, name: "Data credits on screen", desc: "Small text in a corner naming the sources of the imagery, elevation and weather around you. On by default: many of the data licences ask for visible credit. Hidden in the pause menu and the big map." },
      { id: "creditsCorner", type: "select", default: "bottom-left", name: "Data credits corner", desc: "The screen corner of the data credits.", showIf: c => c.creditsVisible !== false,
        options: [ { label: "Bottom left", value: "bottom-left" }, { label: "Bottom right", value: "bottom-right" }, { label: "Top left", value: "top-left" }, { label: "Top right", value: "top-right" } ] },
      { id: "creditsSize", type: "select", default: "small", name: "Data credits size", desc: "Text size of the data credits.", showIf: c => c.creditsVisible !== false,
        options: [ { label: "Small", value: "small" }, { label: "Normal", value: "normal" } ] },
      { id: "mainMenuTile", type: "bool", default: true, name: "BeamNG.Earth on the main menu", desc: "A BeamNG.Earth tile in the place of Quick-Start Experiences on the game's main menu: a click starts BeamNG.Earth where you left off. Quick-Start stays on the menu's Discover page. Off: the stock tile. Takes effect the next time the main menu opens." },
    ],
  },
  {
    name: "Multiplayer",
    items: [
      { id: "beammpOnLaunch", type: "bool", default: true, name: "Start BeamMP with BeamNG.Earth", desc: "The BeamNG.Earth app starts BeamMP (multiplayer) with the game, so BeamNG.Earth servers show in BeamMP's server browser (main menu, More, BeamMP, the BeamNG.Earth category). Takes effect at the next start of the app." },
      { id: "beammpLauncher", type: "path", what: "beammp", name: "BeamMP launcher", placeholder: "Path to BeamMP-Launcher (the program or its folder)", desc: "The BeamMP launcher the app starts: the one you chose, else the one it found. Change... opens your system's file window (it may open behind the game: Alt+Tab to it); or type or paste its path below and press Use. Used from the next start of the app." },
    ],
  },
  {
    name: "Storage",
    items: [
      { id: "cacheUsage", type: "info", name: "Download cache", desc: "Elevation, imagery and map data kept on disk so places you visited load without downloading again: the space in use, the limit and the number of files." },
      { id: "cacheCapGb", type: "number", default: 20, min: 0, unit: "GB", name: "Cache size limit (GB)", desc: "The most the download cache may use, in GB: type a number and press Enter (0: no limit). Over the limit the files used longest ago are removed (never what this session used in the last hour), and pre-cached areas and routes are kept." },
      { id: "routeDownload", type: "select", default: "ahead", name: "Download along the GPS route", desc: "When you plan a GPS route, its elevation and road and building data are downloaded ahead in the background, so the drive loads faster. Ahead: the next 12 miles. Whole route: all of it (up to 300 miles). To keep a route for good, with its aerial photos, use Pre-cache route on the map's GPS box.",
        options: [ { label: "Off", value: "off" }, { label: "Ahead (12 miles)", value: "ahead" }, { label: "Whole route", value: "route" } ] },
      { id: "cacheDir", type: "path", what: "cache", name: "Cache folder", placeholder: "Folder for the download cache, or default", desc: "Where the download cache is kept, e.g. on another drive. Change... opens your system's folder window (it may open behind the game: Alt+Tab to it); or type or paste a folder below and press Use (default: .cache/beamng-earth in your home folder). Used from the next start of the app; move the old folder's contents there first to keep what is downloaded." },
      { id: "cacheClear", type: "action", name: "Clear cache", desc: "Deletes the downloaded elevation and imagery. What this session used and the gravity model stay. Places are downloaded again when you visit them." },
    ],
  },
  {
    name: "Performance",
    intro: "How much of your CPU and memory the BeamNG.Earth app may use to build the world around you.",
    items: [
      { id: "serverCores", type: "select", default: "auto", name: "World server CPU cores", desc: "The CPU cores the app builds the map on; the game keeps the others. Auto: a quarter of your cores (one on a 4-core CPU). On an older CPU where the map loads slowly or pauses while you drive, 2 can load it much faster, at a few frames per second. The app never takes more than half your cores (on a CPU with two kinds of cores, half your CPU threads).",
        note: RESTART_NOTE,
        options: [ { label: "Auto", value: "auto" }, { label: "1", value: "1" }, { label: "2", value: "2" }, { label: "3", value: "3" }, { label: "4", value: "4" }, { label: "6", value: "6" }, { label: "8", value: "8" } ] },
      { id: "serverCoreClass", type: "select", default: "auto", name: "World server CPU core type", desc: "Only for CPUs with two kinds of cores (Intel 12th gen and newer: performance and efficiency cores); on other CPUs this changes nothing. Auto: the app gets the efficiency cores (up to half your CPU threads) plus at least one performance core (more only while its share is short, e.g. with few efficiency cores), and the game keeps at least four performance cores (with four or fewer, the app gets efficiency cores only). A number you pick under World server CPU cores is the most the app takes: it counts cores of either kind (in Auto one performance core, then efficiency cores, then more performance cores if the number needs them), stays within half your CPU threads, and can leave the game fewer than four performance cores (always at least one). Performance: the app starts on performance cores only, which may load the map faster but leaves the game fewer of them; where the game cannot spare one (without a number, a CPU with four or fewer performance cores), the app uses Auto instead. Efficiency: the app takes the efficiency cores first, as before.",
        note: RESTART_NOTE,
        options: [ { label: "Auto", value: "auto" }, { label: "Performance cores", value: "performance" }, { label: "Efficiency cores first", value: "efficiency" } ] },
      { id: "serverPriority", type: "select", default: "low", name: "World server priority", desc: "Low (the default): the game always comes first, the map can take longer to load. Normal: the app gets its fair share, so the map loads faster on a busy CPU, at a few frames per second.",
        note: RESTART_NOTE,
        options: [ { label: "Low", value: "low" }, { label: "Normal", value: "normal" } ] },
      { id: "teleportPriority", type: "bool", default: false, name: "Full priority loading", desc: "When you join the world and after a teleport, the app builds the place on every CPU core and the game keeps only two, until the place around you has finished loading. The new place loads much faster; the game runs at a lower frame rate meanwhile. Takes effect at your next teleport or the next time you join." },
      { id: "memoryUsage", type: "info", name: "World server memory", desc: "The memory the BeamNG.Earth app holds now to build the world (all its processes together), and its limit. The game's own memory is not counted." },
      { id: "maxRamGb", type: "select", default: "auto", name: "Max RAM for BeamNG.Earth", desc: "The most memory the BeamNG.Earth app may use to build the world, all its processes together; the game's own memory is not counted. Auto: a third of your computer's memory below 24 GB (5 GB on a 16 GB PC, at least 1.5 GB), and 60 % of it on a bigger computer, at most 24 GB (19 GB on a 32 GB PC). Near the limit the app drops its caches and restarts its busiest helper processes, and it uses less while your computer is short of memory, but never less than 3 GB (the least it needs). Lower it if the game stutters while other programs are open; the world then loads more slowly. More than Auto rarely loads faster.",
        note: "The limit takes effect at once; the app's caches and helper processes are sized for it when the world server restarts (Restart world server at the top of the page) or BeamNG.Earth starts again.",
        options: [ { label: "Auto", value: "auto" }, { label: "3 GB", value: "3" }, { label: "4 GB", value: "4" }, { label: "6 GB", value: "6" }, { label: "8 GB", value: "8" }, { label: "12 GB", value: "12" }, { label: "16 GB", value: "16" }, { label: "24 GB", value: "24" }, { label: "32 GB", value: "32" } ] },
    ],
  },
  {
    // third-party add-ons (EarthAddons.vue, earthAddonsStore.js): the page is the add-ons' own view, no settings rows
    name: "Add-ons",
    addons: true,
    items: [],
  },
  {
    name: "Feedback",
    items: [
      { id: "reportOpen", type: "feedback", what: "report", label: "Report", name: "Report an issue or idea", desc: "Closes this page, takes a screenshot, the location, the frame rate and your hardware and graphics settings, then opens a window to pick the kind (map issue, performance issue, bug, idea), give a title and describe it. Saves a ready-to-post GitHub issue (issue.md). Also Ctrl+Shift+E while driving." },
      { id: "profilerOpen", type: "feedback", what: "profiler", label: "Start profiler", name: "Performance profiler", desc: "Closes this page and records 30 s of frame times while you drive (every hitch with its place), then opens the same window as a performance issue. Also Ctrl+Shift+Y while driving." },
      { id: "reportPost", type: "links", name: "Posting it", desc: "After saving, the window shows the folder and opens the GitHub new-issue page. Edit issue.md and drag screenshot.jpg into the issue. GitHub issues opens the project's issues in your browser.",
        links: [ { label: "GitHub issues", url: "https://github.com/TecnaGamer/BeamNG.Earth/issues" } ] },
    ],
  },
  {
    name: "About",
    items: [
      { id: "links", type: "links", name: "BeamNG.Earth", desc: "The project on GitHub (code, releases, issues), the TGForever Discord (help and news) and Ko-fi and Patreon (support the development). Opens in your browser.",
        links: [ { label: "GitHub", url: "https://github.com/TecnaGamer/BeamNG.Earth" }, { label: "Discord", url: "https://discord.gg/tgf" }, { label: "Ko-fi", url: "https://ko-fi.com/tecnagamer" }, { label: "Patreon", url: "https://www.patreon.com/tecnagamer" } ] },
      { id: "connection", type: "info", name: "Companion app", desc: "The connection to the BeamNG.Earth app (127.0.0.1:47613) that builds the world, and the session id it gave this game." },
      { id: "anchor", type: "info", name: "World origin", desc: "The current world origin (anchor) and its latitude / longitude. A rebase moves it under you." },
      { id: "player", type: "info", name: "Your position", desc: "Your latitude / longitude and the distance from the world origin." },
      { id: "weather", type: "info", name: "Weather data", desc: "Real weather from Open-Meteo.com, every 10 min or 25 km." },
      { id: "gravity", type: "info", name: "Gravity", desc: "The gravity in use: the real value (WGS84 normal plus EGM2008) or normal gravity by latitude." },
      { id: "contributors", type: "contributors", name: "Contributors", desc: "The GitHub users whose code is merged into this version. Thank you! Click a name to open their GitHub page." },
      { id: "credits", type: "text", name: "Data credits now", desc: "The data credits for what is around you now, as drawn in the screen corner." },
      { id: "attribution", type: "text", name: "Data sources", desc: "Credits for the elevation and imagery sources in use." },
      { id: "weatherSounds", type: "text", name: "Weather sounds", desc: "Where the thunder and rain sounds come from (CREDITS.md)." },
    ],
  },
  {
    name: "Developer",
    devPresets: true,
    items: [
      { id: "tint", type: "dev", name: "LOD tint", desc: "Tints every far tile by its level: green = matches the physics ground, cyan L0, blue L1, purple L2, orange to red coarser. Session only." },
      { id: "outlines", type: "dev", name: "Tile outlines", desc: "Outlines of the tiles near you, coloured by level or state: grey hidden-loaded, yellow in a crossover, magenta previous anchor, red doomed. Session only." },
      { id: "loading", type: "dev", name: "Loading heat", desc: "Queued tiles flash; the next 10 imports are numbered in the order they will load. Session only." },
      { id: "physics", type: "dev", name: "Physics block", desc: "The collidable terrain square, the pending one (dashed) and the terrain-follow prepare / commit squares. Session only." },
      { id: "physicsTerrain", type: "dev", name: "Show physics terrain", desc: "Renders the invisible physics terrain so it can be compared with the visible tiles. Session only." },
      { id: "rings", type: "dev", name: "Rings", desc: "Near-detail radii, the rebase and prefetch circles and the far-field square. Session only." },
      { id: "probe", type: "dev", name: "Under-car probe", desc: "A line at the car: physics ground vs the visible tile; red when the tile under the car is not the exact level or is more than 5 cm off. Session only." },
      { id: "stats", type: "dev", name: "Stats panel", desc: "Frame times, governor budget, imports and deletes per second, queue, objects, pops, failures, server backlog. Session only." },
      { id: "graphs", type: "dev", name: "Graphs panel", desc: "60 s plots of frame time, queue length, imports per second and speed. Session only." },
      { id: "map", type: "dev", name: "Mini-map panel", desc: "Top-down map of the tiles around you; click a tile to inspect it. Session only." },
      { id: "controls", type: "dev", name: "Controls panel", desc: "Overlay toggles, freeze LOD, force rebase, streaming budget, sky mode. Session only." },
      { id: "log", type: "dev", name: "Event log", desc: "The last 50 mod events (terrain commits, rebases, pops, failures, status). Session only." },
      { id: "devOutlineKm", type: "float", min: 0.5, max: 20, step: 0.5, default: 3, name: "Outline radius (km)", desc: "Tile outlines and loading heat are drawn within this distance of you." },
      { id: "devMapKm", type: "float", min: 1, max: 80, step: 1, default: 10, name: "Mini-map radius (km)", desc: "The mini-map's initial zoom." },
    ],
  },
]

// Each page's icon (the pause menu's side buttons take the icon's name, LayoutMenu's tabs the icon) and its button id
// (the first keeps the old Mods-tab button's id: settings.lua M.BUTTON_ID, pageExists)
export const PAGE_ICONS = { Graphics: "eyeOutlineOpened", World: "globe", Weather: "weather", "Air traffic": "globe", Experimental: "test", Interface: "cogOutline",
  Multiplayer: "peopleOutline", Storage: "floppyDisk", "Add-ons": "puzzleModule", Feedback: "bug", About: "info",
  Developer: "code" }
// (a name with a space, "Air traffic": a dash in its id)
export const pageId = (name, i) => i === 0 ? "beamngEarth-settings" : "beamngEarth-settings-" + name.toLowerCase().replace(/[^a-z0-9-]+/g, "-")

// The quality presets' cards (settings.lua PRESETS: what each sets)
export const qualityPresets = [
  { id: "low", name: "Low", short: "Thin forests, no grass, 40 km view", desc: "For older laptops and weak GPUs: fewer, nearer trees and buildings, no grass, coarser distant terrain, a lighter ground photo (1024), the lighter 2 m ground grid, few lamp lights at night, a 40 km view distance and at most 2 parked cars out at once while the game's parked-car amount is at its default (an amount you set yourself is kept)." },
  { id: "medium", name: "Medium", short: "Lighter forests, light grass", desc: "Somewhat thinner and nearer forests, light grass, the lighter 2 m ground grid and few lamp lights at night, the real horizon, and at most 2 parked cars out at once while the game's parked-car amount is at its default (an amount you set yourself is kept). The Steam Deck's preset." },
  { id: "high", name: "High", short: "The full look", desc: "Normal trees, buildings, terrain and grass, all lamp lights, the real horizon (BeamNG.Earth's look before presets existed)." },
  { id: "ultra", name: "Ultra", short: "Denser, farther forests", desc: "Denser and farther forests, buildings farther out, finer distant terrain, thick grass and more lamp lights at night. For strong GPUs." },
  { id: "extreme", name: "Extreme", short: "Everything at its most", desc: "Every setting at its most, out to the real horizon: the finest distant terrain, the sharpest ground photo (4096), the densest forests and buildings as far as they go, far grass and the most detailed objects. For the strongest PCs only: new places take longer to build and the frame rate drops." },
]

export const devPresets = [
  { id: "off", label: "Off" },
  { id: "lod", label: "LOD" },
  { id: "loading", label: "Loading" },
  { id: "physics", label: "Physics" },
  { id: "all", label: "All" },
]

export const config = ref({})
export const status = ref({})
// A dependent row's needed switch as in effect: its running value when the server has it fixed (set by hand:
// core.restartState fixedParents), else the page's choice (Codex r279-round2 P2: a fixed-on Winter keeps its rows).
function parentOn(c, k) {
  const f = status.value.restart && status.value.restart.fixedParents
  return (f && typeof f[k] === "boolean" ? f[k] : c[k]) !== false
}
export const dev = ref({ on: {}, lastPreset: "lod", active: false })
export const help = ref(null)          // the setting pointed at (the side card's help)
export const cacheConfirm = ref(false) // Clear cache: the confirmation is showing
export const cacheBusy = ref(false)    // Clear cache: sent, waiting for the server's answer
export const cacheResult = ref("")     // "Freed 1.2 GB" / an error
let cacheClearsAt = 0                  // status.cache.clears when the clear was sent
let cacheSentAt = 0
let lastWriteAt = 0 // a poll answered just after a uiSet may carry the value from before it
export const pathText = ref({ cache: "", beammp: "" }) // the typed paths
export const pathBusy = ref("")   // the path ('cache' / 'beammp') whose answer is awaited (its window open, or typed)
export const pathPick = ref(false) // ... from the system's window
export const pathMsg = ref({})    // path -> the server's last answer { ok, text }
let pathAnswers = 0               // status.paths.answers when it was sent
let pathSentAt = 0
export const optionConfig = { value: o => o.value, label: o => o.label }    // (BngSelect: our options' fields)
export const presetLine = computed(() => {
  const p = qualityPresets.find(q => q.id === config.value.quality)
  return p ? `${p.name}: ${p.desc}` : ""
})
export const visibleItems = category => category.items.filter(it => !it.showIf || it.showIf(config.value))
export const categoryNamed = name => settingsSchema.find(c => c.name === name) || settingsSchema[0]

// Extract global defaults (persisted settings only)
export const defaultSettings = {}
settingsSchema.forEach(cat => {
  cat.items.forEach(item => { if (item.default !== undefined && !item.virtual) defaultSettings[item.id] = item.default })
})

export const connectionText = computed(() => {
  const s = status.value
  if (!s.connection) return "Mod not loaded"
  let t = s.connection
  if (s.session) t += ` (session ${s.session})`
  if (s.lastError) t += ` - ${s.lastError}`
  return t
})

export const statusText = computed(() => status.value.status || "-")
// Off the BeamNG.Earth level (a stock level, the main menu) the settings are saved but nothing applies them until the
// level loads (issue #1284: the pause menu's tab on West Coast USA looked as if it did nothing). Strictly false: the
// first poll's answer, not the empty status before it.
export const offLevel = computed(() => status.value.connection !== undefined && status.value.inOurLevel === false)

// "Restart world server": the box at the top of each page (earthRestart.js) while a setting waits for a restart or one
// is under way; the button asks the Lua side (settings.uiRestartServer), the poll shows the phases
const settingNames = {}
settingsSchema.forEach(cat => cat.items.forEach(item => { if (item.id && item.name) settingNames[item.id] = item.name }))
export const restartSent = ref("")     // the request's error, if it was not sent
export const restart = computed(() => {
  const p = status.value.paths      // (the cache folder chosen for the next start: a restart takes it too)
  const more = p && p.cacheNext && p.cacheDir && p.cacheNext !== p.cacheDir ? ["Download cache folder"] : []
  const v = restartView(status.value.restart, id => settingNames[id], more)
  return restartSent.value && !v.busy ? { ...v, show: true, level: "warn", note: restartSent.value } : v
})
export function restartServer() {
  restartSent.value = ""
  engineLua("beamngEarth_settings and beamngEarth_settings.uiRestartServer and beamngEarth_settings.uiRestartServer() or nil", res => {
    if (!res || !res.ok) restartSent.value = (res && res.error) || "mod not loaded"
    refresh()
  })
}

// the connection banner's state line (core.banner(): starting / not running / lost / offline / degraded
// / connected, plus the edge guard's line) and its level (info / ok / warn / error)
export const bannerText = computed(() => (status.value.banner && status.value.banner.text) || "")
export const bannerLevel = computed(() => (status.value.banner && status.value.banner.level) || "info")
// a newer version on GitHub: { current, latest, url } (core.updateInfo)
export const update = computed(() => status.value.update || null)
// a link from the About page, in the system's browser through the server (core.openPage: the game's openWebBrowser
// refuses GitHub, Discord and Ko-fi, "unable to open webpage due to domain filter"; the server opens only the
// page's own links and GitHub profiles, updates.openable)
export function openLink(url) {
  if (typeof url === "string" && url.startsWith("https://")) {
    engineLua(`if beamngEarth_core and beamngEarth_core.openPage then beamngEarth_core.openPage(${JSON.stringify(url)}) end`)
  }
}

export function openUpdate() {
  const url = update.value && update.value.url
  if (url) engineLua(`openWebBrowser(${JSON.stringify(url)})`)
}

export function fmt(v, digits) {
  return (typeof v === "number") ? v.toFixed(digits) : "-"
}

export function infoValue(item) {
  const s = status.value
  if (item.id === "connection") return connectionText.value
  if (item.id === "anchor") return s.anchorId ? `#${s.anchorId}  ${fmt(s.anchorLat, 5)}, ${fmt(s.anchorLon, 5)}` : "none"
  if (item.id === "player") return (typeof s.playerLat === "number") ? `${fmt(s.playerLat, 5)}, ${fmt(s.playerLon, 5)}  (${fmt(s.dist / 1000, 1)} km from origin)` : "-"
  if (item.id === "attribution") return s.attribution || "-"
  if (item.id === "weatherSoundNow") return s.weatherSound || "Pre-recorded"
  if (item.id === "weatherSounds") return "Thunder and rain generated by BeamNG.Earth's own synthesiser (native/weathersynth): no recordings."
  if (item.id === "credits") return s.credits || "-"
  if (item.id === "weather" || item.id === "weatherNow") return s.weather || "-"
  if (item.id === "gravity") return s.gravity || "-"
  if (item.id === "airTrafficNow") return s.airTraffic || "Off"
  if (item.id === "airTrafficCredit") return "Aircraft data: adsb.lol (ODbL), airplanes.live and adsb.fi (https://adsb.fi), live from their volunteer receivers. Flight routes: adsbdb.com. Aircraft models, sounds and the add-on's code: devo343 (Live Air Traffic). Close-up jet sound: Pixabay. If you can, support these networks by feeding them with an ADS-B receiver."
  if (item.id === "cacheUsage") return (s.cache && s.cache.line) || "-"
  if (item.id === "memoryUsage") return (s.memory && s.memory.line) || "-"
  return ""
}

function luaValue(val) {
  if (typeof val === "boolean") return val ? "true" : "false"
  if (typeof val === "number") return String(val)
  return JSON.stringify(String(val))
}

export function showWelcome() {
  engineLua("if beamngEarth_settings and beamngEarth_settings.showWelcome then beamngEarth_settings.showWelcome() end")
}

// Feedback buttons: settings.lua closes the menu, then opens the report window or starts the profiler
export function openFeedback(what) {
  engineLua(`if beamngEarth_settings and beamngEarth_settings.feedback then beamngEarth_settings.feedback(${JSON.stringify(what)}) end`)
}

export function engineLua(script, cb) {
  if (!window.bngApi || !window.bngApi.engineLua) return
  window.bngApi.engineLua(script, cb)
}

// The poll refreshes the values too: weather.lua / sky.lua switch Weather and Sky to Manual by
// themselves when they are changed in the game, and the dropdowns show it within 2 s.
export function applyState(state) {
  if (!state) return
  if (state.settings && Date.now() - lastWriteAt > 1000) config.value = { ...defaultSettings, ...state.settings }
  if (state.status) status.value = state.status
  const c = status.value.cache
  if (cacheBusy.value && c && c.clears > cacheClearsAt) { // the server's answer to our clear
    cacheBusy.value = false
    cacheResult.value = `Freed ${c.clearedText || "0 MB"}`
  } else if (cacheBusy.value && Date.now() - cacheSentAt > 120000) { // a server without the cache, or gone
    cacheBusy.value = false
    cacheResult.value = "No answer from the server"
  }
  const p = status.value.paths
  if (pathBusy.value && p && p.answers > pathAnswers && p.result) { // the server's answer to our choice
    pathMsg.value = { ...pathMsg.value, [p.result.what]: p.result }
    if (p.result.ok) pathText.value = { ...pathText.value, [p.result.what]: "" }
    pathBusy.value = ""
  } else if (pathBusy.value && Date.now() - pathSentAt > (pathPick.value ? 960000 : 30000)) {
    pathMsg.value = { ...pathMsg.value, [pathBusy.value]: { ok: false, text: "No answer from the server" } }
    pathBusy.value = ""
  }
  if (airPending.value && !pendingActive(true, airPendingAt, Date.now(), status.value.airTraffic)) airPending.value = false
  if (state.dev) dev.value = state.dev
}

// The cache folder and the BeamMP launcher: what they are now (the server's app_paths) or the last answer
export function pathNote(item) {
  const m = pathMsg.value[item.what]
  if (m) return m.text
  if (pathBusy.value === item.what) return pathPick.value ? "Pick it in the window that opened (Alt+Tab if it is behind the game)" : "..."
  const p = status.value.paths
  if (!p) return "-"
  if (item.what === "cache") {
    return p.cacheNext && p.cacheNext !== p.cacheDir ? `In use: ${p.cacheDir}  (after a world server restart: ${p.cacheNext})` : `In use: ${p.cacheDir || "-"}`
  }
  return p.beammp ? `Now: ${p.beammp}` : "None found"
}

export function sendPath(item, pick, text) {
  pathMsg.value = { ...pathMsg.value, [item.what]: null }
  pathAnswers = (status.value.paths && status.value.paths.answers) || 0
  const script = `beamngEarth_settings and beamngEarth_settings.uiPathSet(${JSON.stringify(item.what)}, ${pick ? "true" : "false"}, ${JSON.stringify(text || "")}) or nil`
  engineLua(script, res => {
    if (res && res.ok) { pathBusy.value = item.what; pathPick.value = pick; pathSentAt = Date.now() }
    else pathMsg.value = { ...pathMsg.value, [item.what]: { ok: false, text: (res && res.error) || "mod not loaded" } }
  })
}

export function usePath(item) {
  const t = (pathText.value[item.what] || "").trim()
  if (t && !pathBusy.value) sendPath(item, false, t)
}

// typing in a text box: the game's keys off meanwhile
export function typing(on) { engineLua(`if setCEFTyping then setCEFTyping(${on ? "true" : "false"}) end`) }

export function refresh() {
  engineLua("beamngEarth_settings and beamngEarth_settings.uiState() or nil", applyState)
}

// The settings file's last failed write, said on the page (settings.lua M.commit: a setting read at the server's start
// keeps its saved value; Codex r279-flip3 #3: the answer's error was dropped here). Cleared by the next answer.
export const saveError = ref("")
function saveAnswer(name, res) {
  if (res && typeof res.error === "string" && res.error) saveError.value = `${name}: ${res.error}.`
  else if (res) saveError.value = ""
}

export function updateSetting(key) {
  const script = `beamngEarth_settings and beamngEarth_settings.uiSet(${JSON.stringify(key)}, ${luaValue(config.value[key])}) or nil`
  lastWriteAt = Date.now()
  engineLua(script, res => {
    if (res && res.value !== undefined) config.value[key] = res.value // the Lua side clamps (or kept the saved value)
    if (res && res.quality) config.value.quality = res.quality         // (a graphics knob moved: Custom, or a preset)
    saveAnswer(settingNames[key] || key, res)
  })
}

export function resetSetting(item) {
  config.value[item.id] = item.default
  updateSetting(item.id)
}

// A typed number (type "number"): applied on Enter or when the box loses focus; anything else puts the value back.
export function onNumberEnter(item, text) {
  const n = Number(String(text).trim())
  if (String(text).trim() === "" || !Number.isFinite(n)) return false
  config.value[item.id] = Math.max(item.min ?? -Infinity, Math.min(item.max ?? Infinity, n))
  updateSetting(item.id)
  return true
}

export function onSliderChange(item, val) {
  config.value[item.id] = val
  updateSetting(item.id)
}

export function onSwitchChange(item, val) {
  // a switch with a consent text (the live air traffic): turning it on asks first, in its row
  if (consentNeeded(item, val, config.value, status.value)) {
    consentAsk.value = item.id
    return
  }
  if (item.consent && val !== true) { consentAsk.value = ""; airPending.value = false }
  if (item.consent && val === true) startAirPending()
  config.value[item.id] = val
  updateSetting(item.id)
}

// The consent box (consentAsk: the setting asking): Turn on records the consent version and turns it on (Lua side:
// settings.uiAirTrafficConsent), Cancel leaves it off.
export const consentAsk = ref("")
export const airPending = ref(false)   // the air traffic was turned on and has not shown data yet ("Starting...")
let airPendingAt = 0
function startAirPending() { airPending.value = true; airPendingAt = Date.now() }
export function acceptConsent() {
  const v = status.value.airTrafficConsent || 1
  consentAsk.value = ""
  startAirPending()
  lastWriteAt = Date.now()
  config.value.airTrafficConsent = v
  config.value.airTraffic = true
  engineLua(`beamngEarth_settings and beamngEarth_settings.uiAirTrafficConsent(${v}) or nil`, res => {
    if (res && res.value !== undefined) config.value.airTraffic = res.value
  })
}
export function cancelConsent() { consentAsk.value = "" }

export function onDevChange(item, val) {
  dev.value.on[item.id] = val
  engineLua(`beamngEarth_settings and beamngEarth_settings.uiDevSet(${JSON.stringify(item.id)}, ${luaValue(val)}) or nil`, state => {
    if (state) dev.value = state
  })
}

export function applyDevPreset(name) {
  engineLua(`beamngEarth_settings and beamngEarth_settings.uiDevPreset(${JSON.stringify(name)}) or nil`, state => {
    if (state) dev.value = state
  })
}

// Clear cache: the button asks first (cacheConfirm), Clear sends it; the poll sees the answer
export function askClearCache() {
  cacheResult.value = ""
  cacheConfirm.value = true
}

export function confirmClearCache() {
  cacheConfirm.value = false
  cacheClearsAt = (status.value.cache && status.value.cache.clears) || 0
  engineLua("beamngEarth_settings and beamngEarth_settings.uiCacheClear() or nil", res => {
    if (res && res.ok) { cacheBusy.value = true; cacheSentAt = Date.now() }
    else cacheResult.value = (res && res.error) || "mod not loaded"
  })
}

export function selectOption(item, val) {
  if (item.id === "grass") { setGrass(val); return }
  config.value[item.id] = val
  updateSetting(item.id)
}

// A select's value: the Grass control is two settings (groundCover on / off and groundCoverDensity)
export function valueOf(item) {
  if (item.id === "grass") return config.value.groundCover === false ? "off" : (config.value.groundCoverDensity || "normal")
  return config.value[item.id]
}

export function setGrass(val) {
  if (val === "off") {
    config.value.groundCover = false
    updateSetting("groundCover")
  } else {
    config.value.groundCover = true
    config.value.groundCoverDensity = val
    updateSetting("groundCoverDensity")
    updateSetting("groundCover")
  }
}

// A preset card: settings.lua setQuality sets its knobs and answers with every value
export function setQuality(id) {
  lastWriteAt = Date.now()
  config.value.quality = id
  engineLua(`beamngEarth_settings and beamngEarth_settings.uiSet("quality", ${JSON.stringify(id)}) or nil`, res => {
    if (res && res.settings) config.value = { ...defaultSettings, ...res.settings }
    saveAnswer("Quality preset", res)
  })
}

export function presetName(id) {
  const p = qualityPresets.find(q => q.id === id)
  return p ? p.name : id
}

// the preset the first run's detection picked ("Steam Deck: medium")
export const detectedPick = computed(() => {
  const d = config.value.qualityDetected || ""
  const k = d.lastIndexOf(": ")
  return k >= 0 ? d.slice(k + 2) : ""
})

// Back: to the menu the page was opened from (the pause menu in a level, else the main menu)
export function close() {
  engineLua("if beamngEarth_settings and beamngEarth_settings.closeSettings then beamngEarth_settings.closeSettings() end")
}

// The poll, while any settings page is open (started / stopped by each: a count)
let users = 0
let pollTimer = null
export function startPolling() {
  if (users++ === 0) {
    if (!Object.keys(config.value).length) config.value = { ...defaultSettings }
    refresh()
    pollTimer = setInterval(refresh, 2000) // status lines while a page is open
  }
}
export function stopPolling() {
  if (--users <= 0) {
    users = 0
    if (pollTimer) clearInterval(pollTimer)
    pollTimer = null
  }
}
