// BeamNG.Earth's settings: the schema, the presets and the state shared by the settings pages (the pause menu's
// BeamNG.Earth tab: EarthSettingsPage.vue per page, EarthSettingsSide.vue beside them; and the full page
// EarthSettings.vue, a route of its own for the main menu). One state for all of them (this module is loaded once):
// the setting pointed at in a page shows its help in the side card. Lua side: lua/ge/extensions/beamngEarth/settings.lua.
import { ref, computed } from "vue"
import { t, criticalText, confirmationShown, startLocalization, watchLocale, readyLocalization, number } from "./i18n.js"
export { startLocalization, watchLocale, readyLocalization, t as translateUI }
import { restartView } from "./earthRestart.js"
import { consentNeeded, pendingActive } from "./airConsentView.js"

// The settings the world server reads only when it starts (server/srvrestart.py): the page offers "Restart world server"
// once one of them differs from the value the server started with (earthRestart.js)
const RESTART_NOTE = "settings.note.serverRestart"
// Mirrors lua/ge/extensions/beamngEarth/settings.lua SCHEMA (the Lua side validates and clamps). Sections down the
// left; Graphics first (the quality presets: settings.lua PRESETS).
export const settingsSchema = [
  {
    name: "Graphics", label: "settings.page.graphics",
    presets: true,
    intro: "settings.intro.graphics",
    items: [
      { id: "terrainDetail", type: "select", default: "normal", name: "settings.item.terrainDetail.name", desc: "settings.item.terrainDetail.desc",
        options: [ { label: "settings.option.low", value: "low" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.high", value: "high" }, { label: "settings.option.ultra", value: "ultra" }, { label: "settings.option.extreme", value: "extreme" } ] },
      { id: "lodPx", type: "float", min: 0, max: 8, step: 0.5, default: 0, name: "settings.item.lodPx.name", desc: "settings.item.lodPx.desc" },
      { id: "groundPhoto", type: "select", default: "2048", name: "settings.item.groundPhoto.name", desc: "settings.item.groundPhoto.desc",
        note: "settings.item.groundPhoto.note",
        options: [ { label: "settings.option.1024light", value: "1024" }, { label: "settings.option.2048default", value: "2048" }, { label: "settings.option.4096sharpest", value: "4096" } ] },
      { id: "groundSource", type: "select", default: "generated", name: "Ground", desc: "Where the colour of the ground and the roofs comes from. Generated (the default): made from 10 m satellite colour and the map (land cover, fields, parks, pitches, squares, pools, paths, hedges, streams, tree heights, roads and buildings), with no 1 m aerial photos to download: places load faster, most where the photo servers are slow or have no photos, but the ground shows less real detail where the map has none (unmapped ponds, drives and yards, crop stripes), and roofs take their mapped or typical colours. Aerial photos: the real 1 m photos where a free source exists (each square waits for its photo downloads, so places load more slowly where the photo servers are slow). Places you visited before are built again once.",
        note: RESTART_NOTE,
        options: [ { label: "Generated (default)", value: "generated" }, { label: "Aerial photos", value: "photos" } ] },
      { id: "naturalCliffs", type: "bool", default: true, name: "Natural cliffs", desc: "Rock faces, outcrops and scattered rocks on steep terrain.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true },
      { id: "cliffRoadCuts", type: "bool", default: true, name: "Road-cut cliffs", desc: "Exposed rock faces and associated rocks where roads cut into hillsides.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true },
      { id: "cliffTextures", type: "select", default: "bundled", name: "Cliff textures", desc: "Bundled textures use less memory. Optional 4K textures add close-up detail and need an extra download. If unavailable, bundled textures are used.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true, options: [{ label: "Bundled", value: "bundled" }, { label: "4K (optional download)", value: "4k" }] },
      { id: "cliffDetail", type: "select", default: "normal", name: "Cliff detail", desc: "Low and Medium build simpler nearby cliffs. Higher settings keep detailed cliff shapes farther away. Texture sharpness stays the same. Graphics presets also set this choice.", note: RESTART_NOTE, showIf: () => status.value.cliffsAvailable === true,
        options: [ { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "Normal", value: "normal" }, { label: "High", value: "high" }, { label: "Extreme", value: "extreme" } ] },
      { id: "groundGrid", type: "select", default: "1", name: "settings.item.groundGrid.name", desc: "settings.item.groundGrid.desc",
        note: RESTART_NOTE,
        options: [ { label: "settings.option.1mdefault", value: "1" }, { label: "settings.option.2mlighter", value: "2" } ] },
      { id: "terrainShadows", type: "bool", default: true, name: "settings.item.terrainShadows.name", desc: "settings.item.terrainShadows.desc" },
      { id: "trees", type: "select", default: "normal", name: "settings.item.trees.name", desc: "settings.item.trees.desc",
        options: [ { label: "settings.option.lowest", value: "lowest" }, { label: "settings.option.low", value: "low" }, { label: "settings.option.medium", value: "medium" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.high", value: "high" }, { label: "settings.option.ultra", value: "ultra" }, { label: "settings.option.extreme", value: "extreme" } ] },
      { id: "treeDistance", type: "select", default: "normal", name: "settings.item.treeDistance.name", desc: "settings.item.treeDistance.desc",
        options: [ { label: "settings.option.nearest", value: "nearest" }, { label: "settings.option.near", value: "near" }, { label: "settings.option.medium", value: "medium" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.far", value: "far" }, { label: "settings.option.farther", value: "farther" }, { label: "settings.option.max", value: "max" } ] },
      { id: "buildingDistance", type: "select", default: "normal", name: "settings.item.buildingDistance.name", desc: "settings.item.buildingDistance.desc",
        options: [ { label: "settings.option.near", value: "near" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.far", value: "far" }, { label: "settings.option.max", value: "max" } ] },
      { id: "objectDetail", type: "select", default: "game", name: "settings.item.objectDetail.name", desc: "settings.item.objectDetail.desc",
        options: [ { label: "settings.option.gamesetting", value: "game" }, { label: "settings.option.low", value: "low" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.high", value: "high" }, { label: "settings.option.ultra", value: "ultra" }, { label: "settings.option.extreme", value: "extreme" } ] },
      { id: "grass", type: "select", virtual: true, default: "normal", name: "settings.item.grass.name", desc: "settings.item.grass.desc",
        options: [ { label: "settings.option.off", value: "off" }, { label: "settings.option.low", value: "low" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.high", value: "high" } ] },
      { id: "grassDistance", type: "select", default: "normal", name: "settings.item.grassDistance.name", desc: "settings.item.grassDistance.desc", showIf: c => c.groundCover !== false,
        options: [ { label: "settings.option.near", value: "near" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.far", value: "far" } ] },
      { id: "rocks", type: "bool", default: true, name: "settings.item.rocks.name", desc: "settings.item.rocks.desc" },
      { id: "powerPlants", type: "bool", default: true, name: "Power plants", desc: "Steam plumes over the real coal, nuclear, gas, oil, biomass and geothermal plants within about 25 miles, drifting with the live wind and growing in cold, damp air; red aviation lights on their towers and chimneys at night; and a generic plant (towers, chimneys, halls) where the map has the plant but none of its buildings. Based on devo343's Earth Power Plants. The mapped cooling towers and chimneys themselves are always drawn as real towers." },
      { id: "plumeDetail", type: "select", default: "high", name: "Steam plume detail", desc: "How many steam puffs the plumes move each frame (the quality presets set it: Low and Medium, the Steam Deck's, use Low). Low suits handhelds.", showIf: c => c.powerPlants === true,
        options: [ { label: "Low", value: "low" }, { label: "Medium", value: "medium" }, { label: "High", value: "high" } ] },
      { id: "nightLights", type: "select", default: "normal", name: "settings.item.nightLights.name", desc: "settings.item.nightLights.desc",
        options: [ { label: "settings.option.few", value: "few" }, { label: "settings.option.normal", value: "normal" }, { label: "settings.option.many", value: "many" } ] },
      { id: "roadDetail", type: "select", default: "full", name: "settings.item.roadDetail.name", desc: "settings.item.roadDetail.desc",
        options: [ { label: "settings.option.off", value: "off" }, { label: "settings.option.basic", value: "basic" }, { label: "settings.option.full", value: "full" } ] },
      { id: "distantTraffic", type: "bool", default: false, name: "settings.item.distantTraffic.name", desc: "settings.item.distantTraffic.desc" },
      { id: "distantTrafficWithoutTraffic", type: "bool", default: false, name: "settings.item.distantTrafficWithoutTraffic.name", desc: "settings.item.distantTrafficWithoutTraffic.desc", showIf: c => c.distantTraffic === true },
      { id: "distantTrafficQuality", type: "select", default: "high", name: "settings.item.distantTrafficQuality.name", desc: "settings.item.distantTrafficQuality.desc", showIf: c => c.distantTraffic === true,
        options: [ { label: "settings.option.low", value: "low" }, { label: "settings.option.medium", value: "medium" }, { label: "settings.option.high", value: "high" } ] },
      { id: "viewDistanceMode", type: "select", default: "horizon", name: "settings.item.viewDistanceMode.name", desc: "settings.item.viewDistanceMode.desc",
        options: [ { label: "settings.option.realhorizon", value: "horizon" }, { label: "settings.option.fixeddistance", value: "fixed" } ] },
      { id: "viewDistanceKm", type: "float", min: 1, max: 1000, step: 1, default: 100, name: "settings.item.viewDistanceKm.name", desc: "settings.item.viewDistanceKm.desc", showIf: c => c.viewDistanceMode === "fixed" },
    ],
  },
  {
    name: "World", label: "settings.page.world",
    items: [
      { id: "skyMode", type: "select", default: "real", name: "settings.item.skyMode.name", desc: "settings.item.skyMode.desc",
        note: "settings.item.skyMode.note",
        options: [ { label: "settings.option.realtime", value: "real" }, { label: "settings.option.manual", value: "manual" } ] },
      { id: "clouds", type: "bool", default: true, name: "settings.item.clouds.name", desc: "settings.item.clouds.desc" },
      { id: "realGravity", type: "bool", default: true, name: "settings.item.realGravity.name", desc: "settings.item.realGravity.desc" },
      { id: "lowFuelPrompt", type: "bool", default: true, name: "settings.item.lowFuelPrompt.name", desc: "settings.item.lowFuelPrompt.desc" },
      { id: "roads", type: "bool", default: true, name: "settings.item.roads.name", desc: "settings.item.roads.desc" },
      { id: "highwaySigns", type: "bool", default: true, name: "settings.item.highwaySigns.name", desc: "settings.item.highwaySigns.desc" },
      { id: "models3dmr", type: "bool", default: true, name: "settings.item.models3dmr.name", desc: "settings.item.models3dmr.desc",
        note: RESTART_NOTE },
      { id: "directionSigns", type: "bool", default: true, name: "settings.item.directionSigns.name", desc: "settings.item.directionSigns.desc" },
      { id: "germanJunctionSigns", type: "bool", default: false, name: "settings.item.germanJunctionSigns.name", desc: "settings.item.germanJunctionSigns.desc" },
      { id: "softDrag", type: "bool", default: false, name: "settings.item.softDrag.name", desc: "settings.item.softDrag.desc" },
      { id: "deckGuard", type: "bool", default: true, name: "settings.item.deckGuard.name", desc: "settings.item.deckGuard.desc" },
      { id: "rumbleStrips", type: "bool", default: true, name: "settings.item.rumbleStrips.name", desc: "settings.item.rumbleStrips.desc" },
      { id: "townSigns", type: "bool", default: true, name: "settings.item.townSigns.name", desc: "settings.item.townSigns.desc" },
      { id: "adaptiveTraffic", type: "bool", default: false, name: "settings.item.adaptiveTraffic.name", desc: "settings.item.adaptiveTraffic.desc" },
      { id: "stationBuses", type: "bool", default: true, name: "Buses at bus stations", desc: "One parked city bus at the bus station nearest you while traffic is on. Spawning it can pause the game for about a second on slower PCs; turn it off to never spawn one. Applies within a few seconds." },
      { id: "autodriveObstacles", type: "bool", default: false, name: "settings.item.autodriveObstacles.name", desc: "settings.item.autodriveObstacles.desc" },
      { id: "autodriveOncomingPass", type: "bool", default: false, name: "settings.item.autodriveOncomingPass.name", desc: "settings.item.autodriveOncomingPass.desc" },
      { id: "rebaseDistance", type: "float", min: 2000, max: 16000, step: 100, default: 15000, name: "settings.item.rebaseDistance.name", desc: "settings.item.rebaseDistance.desc" },
    ],
  },
  {
    // the weather (lua/ge/extensions/beamngEarth/weather.lua; the weather plan 2026-11-24, phase A): Real, a preset or
    // Off, and how it looks; also in the radial menu (Weather)
    name: "Weather",
    intro: "Real weather where you are, a weather of your choice, or Off. Also in the radial menu: Weather. In multiplayer the server can set the weather for everyone; Show rain and snow and Rain visibility stay yours.",
    items: [
      { id: "weatherNow", type: "info", name: "settings.item.weather.name", desc: "settings.item.weather.desc" },
      { id: "weatherMode", type: "select", default: "real", name: "settings.item.weatherMode.name", desc: "settings.item.weatherMode.desc",
        note: "settings.item.weatherMode.note",
        options: [ { label: "settings.option.realweather", value: "real" }, { label: "Preset", value: "preset" }, { label: "Off (game controls)", value: "manual" } ] },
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
    name: "Experimental", label: "settings.page.experimental",
    intro: "Features still being tested. Most are off by default; the ones marked on by default are on unless you turn them off here. Each takes effect when the world server restarts (the Restart world server button at the top of the page; the game stays open). Changing a switch from its default can make BeamNG.Earth build some places itself (the prebuilt shared world data is made for the default settings) and build places you visited again, so first visits may load more slowly.",
    items: [
      { id: "roadSigns", type: "bool", default: true, name: "settings.item.roadSigns.name", desc: "On by default and still being tested: turn it off here if it looks wrong. Ordinary signs where the road data implies them: no entry, dead end, crossings, bends, roundabouts, give way and stop, tunnels, bus stops, in Ukraine, Czechia, Poland and Germany. Needs Roads. Turning it off applies at once.",
        note: RESTART_NOTE },
      { id: "expNlRoadSigns", type: "bool", default: false, name: "settings.item.expNlRoadSigns.name", desc: "settings.item.expNlRoadSigns.desc",
        note: RESTART_NOTE, showIf: c => parentOn(c, "roadSigns") },
      { id: "expRoadRevamp", type: "bool", default: false, name: "settings.item.expRoadRevamp.name", desc: "Experimental Preview, off by default: the road revamp is still in progress and some places may look worse than with it off. It switches on the road revamp's parts below; Road surface overlay and New sidewalks have their own switches and are not included. Lane and width changes aim to follow what the road's speed needs; bridge decks aim to curve over crests and dips to suit their speed; footbridges should not block the road below; abandoned and disused railways should mostly not cross roads (worn heritage lines are still cut at motorways, and abandoned lines at trunk roads); racetracks aim to keep their surface, with any tunnel dug under the track and no street poles or lamps along it; at level crossings the track should run up to the crossing panel, with no buffer stops where a siding is cut at a road and no station platform worked out across a road; tracks beside a road up a hillside should not be buried in a raised bank. It also turns on: wide, rounded cut and fill slopes like the stock maps (with rocks on steep rural cuts), bridge decks that aim to follow the road's curve and bank, and highways built as one continuous road surface, where lanes widen and narrow smoothly, exits split off at their real gore, and bridge decks follow the same surface, aiming to avoid overlapping slabs or parapets across lanes. Places you visited before are built again once.",
        note: RESTART_NOTE },
      { id: "expSurfaceOverlay", type: "bool", default: false, name: "settings.item.expSurfaceOverlay.name", desc: "settings.item.expSurfaceOverlay.desc",
        note: RESTART_NOTE },
      { id: "expNewSidewalks", type: "bool", default: false, name: "settings.item.expNewSidewalks.name", desc: "settings.item.expNewSidewalks.desc",
        note: RESTART_NOTE },
      { id: "expEuScenery", type: "bool", default: false, name: "settings.item.expEuScenery.name", desc: "settings.item.expEuScenery.desc",
        note: RESTART_NOTE },
      { id: "expDropRails", type: "bool", default: true, name: "settings.item.expDropRails.name", desc: "On by default and still being tested: turn it off here if it looks wrong. Should add steel guard rails where the ground falls away beside paved country roads (high embankments, cliffs, the valley side of mountain roads) and none is mapped. Some drops may be missed.",
        note: RESTART_NOTE },
      { id: "expEntranceFlares", type: "bool", default: false, name: "settings.item.expEntranceFlares.name", desc: "settings.item.expEntranceFlares.desc",
        note: RESTART_NOTE },
      { id: "expPriorityStops", type: "bool", default: false, name: "settings.item.expPriorityStops.name", desc: "settings.item.expPriorityStops.desc",
        note: RESTART_NOTE },
      { id: "expRoadBumps", type: "bool", default: false, name: "settings.item.expRoadBumps.name", desc: "settings.item.expRoadBumps.desc",
        note: RESTART_NOTE },
      { id: "expRoughDirt", type: "bool", default: false, name: "settings.item.expRoughDirt.name", desc: "settings.item.expRoughDirt.desc",
        note: RESTART_NOTE },
      { id: "expWearStrips", type: "bool", default: false, name: "settings.item.expWearStrips.name", desc: "settings.item.expWearStrips.desc",
        note: RESTART_NOTE },
      { id: "expGradeGuard", type: "bool", default: false, name: "settings.item.expGradeGuard.name", desc: "settings.item.expGradeGuard.desc",
        note: RESTART_NOTE },
      { id: "expTerrainBumps", type: "bool", default: false, name: "settings.item.expTerrainBumps.name", desc: "settings.item.expTerrainBumps.desc",
        note: RESTART_NOTE },
      { id: "expRoadFollow", type: "bool", default: false, name: "Roads follow the land", desc: "Experimental. Roads keep more of the real hills and dips in the ground under them instead of being smoothed flat. Best where the elevation comes from lidar (most of the US and much of Europe); on the coarse global elevation roads get bumpier. Motorways and trunk roads are unchanged.",
        note: RESTART_NOTE },
      { id: "expCliffWalls", type: "bool", default: true, name: "settings.item.expCliffWalls.name", desc: "On by default and still being tested: turn it off here if it looks wrong. Where a country road runs through a deep cutting, the sides should become rock faces instead of dry-stone walls.",
        note: RESTART_NOTE },
      { id: "expTunnelLids", type: "bool", default: false, name: "settings.item.expTunnelLids.name", desc: "settings.item.expTunnelLids.desc",
        note: RESTART_NOTE },
      { id: "expSubseaTunnels", type: "bool", default: false, name: "settings.item.expSubseaTunnels.name", desc: "settings.item.expSubseaTunnels.desc",
        note: RESTART_NOTE },
      { id: "expAiTunnels", type: "bool", default: false, name: "settings.item.expAiTunnels.name", desc: "settings.item.expAiTunnels.desc",
        note: RESTART_NOTE },
      { id: "expRailCollide", type: "bool", default: false, name: "settings.item.expRailCollide.name", desc: "settings.item.expRailCollide.desc",
        note: RESTART_NOTE },
      { id: "expCatenary", type: "bool", default: false, name: "settings.item.expCatenary.name", desc: "settings.item.expCatenary.desc",
        note: RESTART_NOTE },
      { id: "expRailCrossings", type: "bool", default: false, name: "settings.item.expRailCrossings.name", desc: "settings.item.expRailCrossings.desc",
        note: RESTART_NOTE },
      { id: "expRailTunnels", type: "bool", default: false, name: "settings.item.expRailTunnels.name", desc: "settings.item.expRailTunnels.desc",
        note: RESTART_NOTE },
      { id: "expRailCurves", type: "bool", default: false, name: "settings.item.expRailCurves.name", desc: "settings.item.expRailCurves.desc",
        note: RESTART_NOTE },
      { id: "expWatertight", type: "bool", default: false, name: "settings.item.expWatertight.name", desc: "settings.item.expWatertight.desc",
        note: RESTART_NOTE },
      { id: "expCanadaLidar", type: "bool", default: false, name: "settings.item.expCanadaLidar.name", desc: "settings.item.expCanadaLidar.desc",
        note: RESTART_NOTE },
      { id: "expStaleRevisit", type: "bool", default: false, name: "settings.item.expStaleRevisit.name", desc: "settings.item.expStaleRevisit.desc",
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
    name: "Interface", label: "settings.page.interface",
    items: [
      { id: "runtimeProfiler", type: "bool", default: false, name: "settings.item.runtimeProfiler.name", desc: "settings.item.runtimeProfiler.desc" },
      { id: "profilerMode", type: "select", default: "essential", name: "settings.item.profilerMode.name", desc: "settings.item.profilerMode.desc", options: [ { label: "settings.option.essential", value: "essential" }, { label: "settings.option.full", value: "full" } ] },
      { id: "statusBar", type: "bool", default: true, name: "settings.item.statusBar.name", desc: "settings.item.statusBar.desc" },
      { id: "placeNamesOnline", type: "bool", default: true, name: "settings.item.placeNamesOnline.name", desc: "settings.item.placeNamesOnline.desc" },
      { id: "telemetry", type: "bool", default: true, name: "settings.item.telemetry.name", desc: "settings.item.telemetry.desc" },
      { id: "telemetryPerf", type: "bool", default: true, name: "settings.item.telemetryPerf.name", desc: "settings.item.telemetryPerf.desc", showIf: c => c.telemetry !== false },
      { id: "telemetryNet", type: "bool", default: true, name: "settings.item.telemetryNet.name", desc: "settings.item.telemetryNet.desc", showIf: c => c.telemetry !== false },
      { id: "mapPause", type: "bool", default: true, name: "Pause the game while the map is open", desc: "The 2D map pauses the game while it is open and lets it run again when you close it, like the game's own map. Never paused in a BeamMP session (it would stop every car on your screen)." },
      { id: "mapStyle", type: "select", default: "2d", name: "settings.item.mapStyle.name", desc: "settings.item.mapStyle.desc", options: [ { label: "settings.option.2d", value: "2d" }, { label: "settings.option.3dexperimental", value: "3d" } ] },
      { id: "routeAvoidHighways", type: "bool", default: false, name: "settings.item.routeAvoidHighways.name", desc: "settings.item.routeAvoidHighways.desc" },
      { id: "hudVisible", type: "bool", default: false, name: "settings.item.hudVisible.name", desc: "settings.item.hudVisible.desc" },
      { id: "dashboardSatellite", type: "bool", default: true, name: "settings.item.dashboardSatellite.name", desc: "settings.item.dashboardSatellite.desc" },
      { id: "creditsVisible", type: "bool", default: true, name: "settings.item.creditsVisible.name", desc: "settings.item.creditsVisible.desc" },
      { id: "creditsCorner", type: "select", default: "bottom-left", name: "settings.item.creditsCorner.name", desc: "settings.item.creditsCorner.desc", showIf: c => c.creditsVisible !== false,
        options: [ { label: "settings.option.bottomleft", value: "bottom-left" }, { label: "settings.option.bottomright", value: "bottom-right" }, { label: "settings.option.topleft", value: "top-left" }, { label: "settings.option.topright", value: "top-right" } ] },
      { id: "creditsSize", type: "select", default: "small", name: "settings.item.creditsSize.name", desc: "settings.item.creditsSize.desc", showIf: c => c.creditsVisible !== false,
        options: [ { label: "settings.option.small", value: "small" }, { label: "settings.option.normal", value: "normal" } ] },
      { id: "mainMenuTile", type: "bool", default: true, name: "settings.item.mainMenuTile.name", desc: "settings.item.mainMenuTile.desc" },
    ],
  },
  {
    name: "Multiplayer", label: "settings.page.multiplayer",
    items: [
      { id: "beammpOnLaunch", type: "bool", default: true, name: "settings.item.beammpOnLaunch.name", desc: "settings.item.beammpOnLaunch.desc" },
      { id: "beammpLauncher", type: "path", what: "beammp", name: "settings.item.beammpLauncher.name", placeholder: "settings.item.beammpLauncher.placeholder", desc: "settings.item.beammpLauncher.desc" },
    ],
  },
  {
    name: "Storage", label: "settings.page.storage",
    items: [
      { id: "cacheUsage", type: "info", name: "settings.item.cacheUsage.name", desc: "settings.item.cacheUsage.desc" },
      { id: "cacheCapGb", type: "number", default: 20, min: 0, unit: "GB", name: "settings.item.cacheCapGb.name", desc: "settings.item.cacheCapGb.desc" },
      { id: "routeDownload", type: "select", default: "ahead", name: "settings.item.routeDownload.name", desc: "settings.item.routeDownload.desc",
        options: [ { label: "settings.option.off", value: "off" }, { label: "settings.option.ahead12miles", value: "ahead" }, { label: "settings.option.wholeroute", value: "route" } ] },
      { id: "cacheDir", type: "path", what: "cache", name: "settings.item.cacheDir.name", placeholder: "settings.item.cacheDir.placeholder", desc: "settings.item.cacheDir.desc" },
      { id: "cacheClear", type: "action", name: "settings.item.cacheClear.name", desc: "settings.item.cacheClear.desc" },
    ],
  },
  {
    name: "Performance", label: "settings.page.performance",
    intro: "settings.intro.performance",
    items: [
      { id: "serverCores", type: "select", default: "auto", name: "settings.item.serverCores.name", desc: "The CPU cores the app builds the map on; the game keeps the others. Auto: a quarter of your cores (one on a 4-core CPU). On an older CPU where the map loads slowly or pauses while you drive, 2 can load it much faster, at a few frames per second. The app never takes more than half your cores (on a CPU with two kinds of cores, half your CPU threads).",
        note: RESTART_NOTE,
        options: [ { label: "settings.option.auto", value: "auto" }, { label: "settings.option.1", value: "1" }, { label: "settings.option.2", value: "2" }, { label: "settings.option.3", value: "3" }, { label: "settings.option.4", value: "4" }, { label: "settings.option.6", value: "6" }, { label: "settings.option.8", value: "8" } ] },
      { id: "serverCoreClass", type: "select", default: "auto", name: "World server CPU core type", desc: "Only for CPUs with two kinds of cores (Intel 12th gen and newer: performance and efficiency cores); on other CPUs this changes nothing. Auto: the app gets the efficiency cores (up to half your CPU threads) plus at least one performance core (more only while its share is short, e.g. with few efficiency cores), and the game keeps at least four performance cores (with four or fewer, the app gets efficiency cores only). A number you pick under World server CPU cores is the most the app takes: it counts cores of either kind (in Auto one performance core, then efficiency cores, then more performance cores if the number needs them), stays within half your CPU threads, and can leave the game fewer than four performance cores (always at least one). Performance: the app starts on performance cores only, which may load the map faster but leaves the game fewer of them; where the game cannot spare one (without a number, a CPU with four or fewer performance cores), the app uses Auto instead. Efficiency: the app takes the efficiency cores first, as before.",
        note: RESTART_NOTE,
        options: [ { label: "settings.option.auto", value: "auto" }, { label: "Performance cores", value: "performance" }, { label: "Efficiency cores first", value: "efficiency" } ] },
      { id: "serverPriority", type: "select", default: "low", name: "settings.item.serverPriority.name", desc: "settings.item.serverPriority.desc",
        note: RESTART_NOTE,
        options: [ { label: "settings.option.low", value: "low" }, { label: "settings.option.normal", value: "normal" } ] },
      { id: "teleportPriority", type: "bool", default: false, name: "settings.item.teleportPriority.name", desc: "settings.item.teleportPriority.desc" },
      { id: "memoryUsage", type: "info", name: "settings.item.memoryUsage.name", desc: "settings.item.memoryUsage.desc" },
      { id: "maxRamGb", type: "select", default: "auto", name: "settings.item.maxRamGb.name", desc: "settings.item.maxRamGb.desc",
        note: "settings.item.maxRamGb.note",
        options: [ { label: "settings.option.auto", value: "auto" }, { label: "settings.option.3gb", value: "3" }, { label: "settings.option.4gb", value: "4" }, { label: "settings.option.6gb", value: "6" }, { label: "settings.option.8gb", value: "8" }, { label: "settings.option.12gb", value: "12" }, { label: "settings.option.16gb", value: "16" }, { label: "settings.option.24gb", value: "24" }, { label: "settings.option.32gb", value: "32" } ] },
    ],
  },
  {
    // third-party add-ons (EarthAddons.vue, earthAddonsStore.js): the page is the add-ons' own view, no settings rows
    name: "Add-ons", label: "settings.page.addons",
    addons: true,
    items: [],
  },
  {
    name: "Feedback", label: "settings.page.feedback",
    items: [
      { id: "reportOpen", type: "feedback", what: "report", label: "settings.item.reportOpen.label", name: "settings.item.reportOpen.name", desc: "settings.item.reportOpen.desc" },
      { id: "profilerOpen", type: "feedback", what: "profiler", label: "settings.item.profilerOpen.label", name: "settings.item.profilerOpen.name", desc: "settings.item.profilerOpen.desc" },
      { id: "reportPost", type: "links", name: "settings.item.reportPost.name", desc: "settings.item.reportPost.desc",
        links: [ { label: "settings.item.reportPost.link.githubissues", url: "https://github.com/TecnaGamer/BeamNG.Earth/issues" } ] },
    ],
  },
  {
    name: "About", label: "settings.page.about",
    items: [
      { id: "links", type: "links", name: "settings.item.links.name", desc: "settings.item.links.desc",
        links: [ { label: "settings.item.links.link.github", url: "https://github.com/TecnaGamer/BeamNG.Earth" }, { label: "settings.item.links.link.discord", url: "https://discord.gg/tgf" }, { label: "settings.item.links.link.kofi", url: "https://ko-fi.com/tecnagamer" }, { label: "Patreon", url: "https://www.patreon.com/tecnagamer" } ] },
      { id: "connection", type: "info", name: "settings.item.connection.name", desc: "settings.item.connection.desc" },
      { id: "anchor", type: "info", name: "settings.item.anchor.name", desc: "settings.item.anchor.desc" },
      { id: "player", type: "info", name: "settings.item.player.name", desc: "settings.item.player.desc" },
      { id: "weather", type: "info", name: "settings.item.weather.name", desc: "settings.item.weather.desc" },
      { id: "gravity", type: "info", name: "settings.item.gravity.name", desc: "settings.item.gravity.desc" },
      { id: "contributors", type: "contributors", name: "settings.item.contributors.name", desc: "settings.item.contributors.desc" },
      { id: "credits", type: "text", name: "settings.item.credits.name", desc: "settings.item.credits.desc" },
      { id: "attribution", type: "text", name: "settings.item.attribution.name", desc: "settings.item.attribution.desc" },
      { id: "weatherSounds", type: "text", name: "Weather sounds", desc: "Where the thunder and rain sounds come from (CREDITS.md)." },
    ],
  },
  {
    name: "Developer", label: "settings.page.developer",
    devPresets: true,
    items: [
      { id: "tint", type: "dev", name: "settings.item.tint.name", desc: "settings.item.tint.desc" },
      { id: "outlines", type: "dev", name: "settings.item.outlines.name", desc: "settings.item.outlines.desc" },
      { id: "loading", type: "dev", name: "settings.item.loading.name", desc: "settings.item.loading.desc" },
      { id: "physics", type: "dev", name: "settings.item.physics.name", desc: "settings.item.physics.desc" },
      { id: "physicsTerrain", type: "dev", name: "settings.item.physicsTerrain.name", desc: "settings.item.physicsTerrain.desc" },
      { id: "rings", type: "dev", name: "settings.item.rings.name", desc: "settings.item.rings.desc" },
      { id: "probe", type: "dev", name: "settings.item.probe.name", desc: "settings.item.probe.desc" },
      { id: "stats", type: "dev", name: "settings.item.stats.name", desc: "settings.item.stats.desc" },
      { id: "graphs", type: "dev", name: "settings.item.graphs.name", desc: "settings.item.graphs.desc" },
      { id: "map", type: "dev", name: "settings.item.map.name", desc: "settings.item.map.desc" },
      { id: "controls", type: "dev", name: "settings.item.controls.name", desc: "settings.item.controls.desc" },
      { id: "log", type: "dev", name: "settings.item.log.name", desc: "settings.item.log.desc" },
      { id: "devOutlineKm", type: "float", min: 0.5, max: 20, step: 0.5, default: 3, name: "settings.item.devOutlineKm.name", desc: "settings.item.devOutlineKm.desc" },
      { id: "devMapKm", type: "float", min: 1, max: 80, step: 1, default: 10, name: "settings.item.devMapKm.name", desc: "settings.item.devMapKm.desc" },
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
  { id: "low", name: "settings.preset.low.name", short: "settings.preset.low.short", desc: "settings.preset.low.desc" },
  { id: "medium", name: "settings.preset.medium.name", short: "settings.preset.medium.short", desc: "settings.preset.medium.desc" },
  { id: "high", name: "settings.preset.high.name", short: "settings.preset.high.short", desc: "settings.preset.high.desc" },
  { id: "ultra", name: "settings.preset.ultra.name", short: "settings.preset.ultra.short", desc: "settings.preset.ultra.desc" },
  { id: "extreme", name: "settings.preset.extreme.name", short: "settings.preset.extreme.short", desc: "settings.preset.extreme.desc" },
]

export const devPresets = [
  { id: "off", label: "settings.devPreset.off.label" },
  { id: "lod", label: "settings.devPreset.lod.label" },
  { id: "loading", label: "settings.devPreset.loading.label" },
  { id: "physics", label: "settings.devPreset.physics.label" },
  { id: "all", label: "settings.devPreset.all.label" },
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
export const cacheCopy = computed(() => ({
  warning: criticalText("settings.deleteTheDownloadedElevationAnd", "Delete the downloaded elevation and imagery?"),
  accept: criticalText("settings.clear", "Clear"),
  cancel: criticalText("settings.cancel", "Cancel"),
}))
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
// Settings added upstream can carry their English text directly until they have catalog entries.
export const settingText = text => typeof text === "string" && text.startsWith("settings.") ? t(text) : text
export const pageLabel = page => settingText(page.label ?? page.name)
export const optionConfig = { value: o => o.value, label: o => settingText(o.label) }    // (BngSelect: our options' fields)
export const presetLine = computed(() => {
  const p = qualityPresets.find(q => q.id === config.value.quality)
  return p ? `${t(p.name)}: ${t(p.desc)}` : ""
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
  if (!s.connection) return t('settings.modUnavailable')
  let label = s.connection
  if (s.session) label += " (" + t('settings.connectionSession', { id: s.session }) + ")"
  if (s.lastError) label += ` - ${s.lastError}`
  return label
})

const OFFLINE_STATUS = "Offline - using cached data"
export const statusText = computed(() => {
  const message = status.value.statusMessage
  if (message?.key) return t(message.key, message.params)
  const line = status.value.status || "-"
  return typeof line === "string" ? line.replaceAll(OFFLINE_STATUS, () => t("settings.status.offline")) : line
})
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
  const more = p && p.cacheNext && p.cacheDir && p.cacheNext !== p.cacheDir ? [t('settings.downloadCacheFolder')] : []
  const v = restartView(status.value.restart, id => settingText(settingNames[id]), more, t)
  return restartSent.value && !v.busy ? { ...v, show: true, level: "warn", note: restartSent.value } : v
})
export function restartServer() {
  restartSent.value = ""
  engineLua("beamngEarth_settings and beamngEarth_settings.uiRestartServer and beamngEarth_settings.uiRestartServer() or nil", res => {
    if (!res || !res.ok) restartSent.value = (res && res.error) || t('settings.modUnavailableLower')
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
  if (item.id === "anchor") return s.anchorId ? `#${s.anchorId}  ${fmt(s.anchorLat, 5)}, ${fmt(s.anchorLon, 5)}` : t('settings.noOrigin')
  if (item.id === "player") return (typeof s.playerLat === "number") ? t('settings.positionFromOrigin', { latitude: fmt(s.playerLat, 5), longitude: fmt(s.playerLon, 5), distance: number(s.dist / 1000, 1) }) : "-"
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
    cacheResult.value = t('settings.cacheFreed', { size: c.clearedText || "0 MB" })
  } else if (cacheBusy.value && Date.now() - cacheSentAt > 120000) { // a server without the cache, or gone
    cacheBusy.value = false
    cacheResult.value = t('settings.serverTimeout')
  }
  const p = status.value.paths
  if (pathBusy.value && p && p.answers > pathAnswers && p.result) { // the server's answer to our choice
    pathMsg.value = { ...pathMsg.value, [p.result.what]: p.result }
    if (p.result.ok) pathText.value = { ...pathText.value, [p.result.what]: "" }
    pathBusy.value = ""
  } else if (pathBusy.value && Date.now() - pathSentAt > (pathPick.value ? 960000 : 30000)) {
    pathMsg.value = { ...pathMsg.value, [pathBusy.value]: { ok: false, text: t('settings.serverTimeout') } }
    pathBusy.value = ""
  }
  if (airPending.value && !pendingActive(true, airPendingAt, Date.now(), status.value.airTraffic)) airPending.value = false
  if (state.dev) dev.value = state.dev
}

// The cache folder and the BeamMP launcher: what they are now (the server's app_paths) or the last answer
export function pathNote(item) {
  const m = pathMsg.value[item.what]
  if (m) return m.text
  if (pathBusy.value === item.what) return pathPick.value ? t('settings.pickPath') : "..."
  const p = status.value.paths
  if (!p) return "-"
  if (item.what === "cache") {
    return p.cacheNext && p.cacheNext !== p.cacheDir ? t("settings.pathRestart", { path: p.cacheDir, next: p.cacheNext }) : t("settings.pathInUse", { path: p.cacheDir || "-" })
  }
  return p.beammp ? t('settings.pathCurrent', { path: p.beammp }) : t('settings.pathNotFound')
}

export function sendPath(item, pick, text) {
  pathMsg.value = { ...pathMsg.value, [item.what]: null }
  pathAnswers = (status.value.paths && status.value.paths.answers) || 0
  const script = `beamngEarth_settings and beamngEarth_settings.uiPathSet(${JSON.stringify(item.what)}, ${pick ? "true" : "false"}, ${JSON.stringify(text || "")}) or nil`
  engineLua(script, res => {
    if (res && res.ok) { pathBusy.value = item.what; pathPick.value = pick; pathSentAt = Date.now() }
    else pathMsg.value = { ...pathMsg.value, [item.what]: { ok: false, text: (res && res.error) || t('settings.modUnavailableLower') } }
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
    saveAnswer(settingText(settingNames[key]) || key, res)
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
  if (cacheBusy.value) return
  cacheResult.value = ""
  cacheConfirm.value = true
}

export function cancelClearCache() { cacheConfirm.value = false }

export function confirmClearCache(root) {
  if (!cacheConfirm.value || cacheBusy.value || !window.bngApi?.engineLua || !confirmationShown(root, cacheCopy.value)) return
  cacheConfirm.value = false
  cacheBusy.value = true
  cacheSentAt = Date.now()
  cacheClearsAt = (status.value.cache && status.value.cache.clears) || 0
  engineLua("beamngEarth_settings and beamngEarth_settings.uiCacheClear() or nil", res => {
    if (!res?.ok) {
      cacheBusy.value = false
      cacheResult.value = (res && res.error) || t('settings.modUnavailableLower')
    }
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
  return p ? t(p.name) : id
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
