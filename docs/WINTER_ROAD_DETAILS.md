# Winter road details

What a snowy road is like under each wheel, on top of the live grip of Winter (`winter.lua`): grip by tyre, wheel ruts,
drifts, icy and bare spots, drawn on the road and felt by every tyre on its own. It was the add-on Winter Road Grip
(yungdmize). **Off by default**: the settings page, *Experimental*, *Winter road details* (`winterGrip`; shown while Winter
is on).

**Off, it is not loaded and changes nothing** (`settings.lua` `M.APPLY.winterGrip`). Switched off or unloaded, all it changed
is put back: `winter.lua`'s tables, the cars' tyres, the deck materials, the bridges, the decals
(`mod/tests/test_wintergrip.lua`). While the add-on itself is installed and on, the built-in one does nothing.

- The window: **Ctrl+Alt+G** (Options, Controls, Gameplay), or `extensions.beamngEarth_wintergrip.toggleWindow()`.
- Its settings: `settings/winterRoadGrip.json` in the user folder (the add-on's file).
- Files: `wintergrip.lua` (settings, the tick, the window), `wintergrip/` (`tune` grip values, `patches` where spots and ruts
  lie, `decals`, `bridges`, `snowdeck`, `asphalt`, `city`), in the car `wintergrip/spotGrip.lua`, textures
  `art/beamngEarth/wintergrip/` (all made by `tools/make_wintergrip_textures.py`; the rest is referenced from the game).
- "Earth" below is BeamNG.Earth without this.

## 1. Grip values

100 % is a real road. A slot's static value gives ~0.9 of itself in g in a full stop, so the presets are measured
friction / 0.9 (Fairbanks stopping tests of Lu 1994 / 1995 and VTI's ice tests, both in WSDOT WA-RD 551.1; a Japanese
study for slush; Russian road guides for loose and sanded snow). Wet and cold dry asphalt and frost are estimates.
Grip at a pavement temperature (static), next to `winter.lua`'s own before the measured stops went in (the first column):

| road | Earth | Winter, 0 °C | Winter, ≤ −15 °C | Studded, 0 °C | Studded, ≤ −15 °C |
|---|---|---|---|---|---|
| damp / wet / salted wet | 0.90 / 0.80 / 0.72 | 0.84 / 0.78 / 0.72 | – | 0.81 / 0.75 / 0.69 | – |
| **cold dry** (≤ 3 °C) | 0.96 | 0.85 | 0.76 (from −20) | 0.82 | 0.73 (from −20) |
| dusting | 0.42 | 0.45 | 0.50 | 0.45 | 0.49 |
| frost | 0.35 | 0.40 | 0.46 | 0.43 | 0.47 |
| slush | 0.40 | 0.39 | – | 0.39 | – |
| packed snow (gritted 0.37) | 0.27 | 0.31 | 0.35 | 0.33 | 0.34 |
| loose snow | 0.38 | 0.30 | 0.33 | 0.31 | 0.33 |
| packed icy | 0.17–0.19 | 0.21–0.23 | 0.26–0.29 | 0.24–0.26 | 0.26–0.28 |
| black ice | 0.18 | 0.21 | 0.29 | 0.25 | 0.28 |
| ice | 0.14 … 0.24 | 0.17–0.19 | 0.27–0.29 | 0.21–0.23 | 0.27–0.29 |
| wet ice | 0.13–0.17 | 0.11–0.15 | – | 0.16–0.20 | – |
| gritted ice | 0.25 | 0.30 | 0.30 | 0.30 | 0.30 |

(a range: + Earth's bonus for a driven-in track.) A **multiplier** (60–250 %) scales all of them, never above dry asphalt.
The window shows Earth's value and the current one side by side (without the frost gain).

- **Cold dry road.** Linear from 3 °C to −20 °C. "Cold road grip loss" (0–250 %) scales how much is taken off dry asphalt.
- **Snow and ice in hard frost** (checkbox, on by default; presets only). Near 0 a film of meltwater lubricates the
  contact, in hard frost there is none. From −3 °C pavement the grip grows, fully at −15 °C: ice a lot, packed snow
  little (the Fairbanks stops were as long at −29 °C as at 0). Ruts and spots have the same gain as the road.
- **Big cities are treated** (checkbox, on by default). Earth salts by street class alone, so in a thaw with night frosts
  every side street of Moscow was black ice. In a town of 100 000 people or more (Earth's own place data; Moscow reaches
  20 km, a million city ~11, the smallest ~6) ice is a wet, salted road down to −15 °C pavement; colder, and on packed
  snow, the street is gritted. No ice spots there on cleared streets. Outside the cities nothing changes.
- Earth's AI margins, ABS fix and status bar text follow the new values by themselves (they read the same tables).

## 2. Spots (the grip is not the same along the road)

Each street follows its own class's road (Earth's P0..P4 rows, by the edge's drivability and posted speed): a cleared
main road gets cleared-road spots while a snowy side street next to it gets snowy ones. On a winter road (cold pavement
or snow on the ground, or any snowy / icy condition) the road gets spots:

| road | spots | what the tyre gets | what you see |
|---|---|---|---|
| cleared (dry / wet, cold) | snow drift 55 %, ice 30 %, slush 15 % | dusting / black ice / slush grip | white snow wisps / dark mirror-smooth glaze / grey-brown wet snow |
| frost | ice, drifts | | |
| slush | ice, drifts, bare tracks | bare = wet asphalt (more grip) | dark wet asphalt |
| packed / loose snow | polished ice 45 %, bare tracks 40 %, deep snow 15 % | | |
| ice | sand 55 %, snow 45 % (both more grip) | gritted floor / snow | brown sand / snow |

- One spot every ~140–230 m of road on average (slider 0–300 %). A drift comes from one side and covers 35–100 % of
  the width; ice and bare tracks lie across the middle; a spot is 3–40 m long.
- **Per tyre:** only the wheels on the spot get its grip (vehicle extension `beamngEarth_wintergrip_spotGrip`, the same call
  Earth's aquaplaning uses; Earth's aquaplaning factor is multiplied in, not overwritten). One wheel on an icy edge
  pulls the car.
- **Drawn on the road** with DecalRoads, exactly where the grip changes: colour and normals from the game's own decal
  textures (`m_snow_road`, `m_gm_wet`, `m_road_wet`), opacity from our masks (`tools/make_wintergrip_textures.py`: ragged edges
  fading out on every side, one mask over the whole spot). Drawn within 250 m, fading out past 300 m.
- **Wheel ruts** on snowy and slushy streets and wherever Earth draws the deck snowy (its cover ≥ 30 %), and a lighter
  "cleared" variant on the smaller cleared roads while the land is snowy: where Earth has no deck mesh the road is its
  whitened satellite photo, whose real tracks run across the lanes, and the ruts cover it. Packed snow
  with two dark wet tracks per lane (lanes from the road graph's lane string, else by width), one DecalRoad per road
  piece within 200 m, our own colour and opacity textures.
- **Grip in the ruts** (option "Ruts change the grip"): per tyre, in a track or on the ridge between / beside the
  tracks, blended over the track's edge (the same geometry as the texture). Cleared road: tracks the road's own grip,
  ridge a dusting of snow (never more than the road). Slush: tracks wet asphalt, ridge the slush. Snow: tracks packed,
  ridge loose snow. Wheels on different sides in different grip pull the car, as crossing a ridge does. A spot under
  the tyre wins over the ruts. Ruts within 150 m are sent to the car; per frame each wheel checks the 2–3 pieces near.
- **Pull of the ruts** (slider "Rut pull", 0–150 %): the tracks are grooves (2 cm on a cleared road, 4 cm in slush,
  5 cm in snow, times twice the slider), a cosine profile ~0.5 m each side of a track's middle. A tyre on a groove's wall is
  pushed toward the middle by its load (the wheel's downForce) times the wall's slope, across the road on its hub
  (`obj:applyForceVectorTime` over the frame): the car is held in the tracks and pushed back as it climbs out, then
  free once over the edge. ~100–300 N a wheel on a cleared road at 50 %.
- **Ruts in the steering wheel** (slider, −300–300 %, 100 by default): an addition to the game's force feedback
  (`hydros.setExternalForce`, the stock hook), up to 1.2 of its 10 at 100 %, divided by the player's own force feedback
  strength; nothing steers the car. It follows the front axle's middle over its pair of tracks: nothing within 8 cm of
  the middle, all of it from 28 cm, let go past the groove's edge, none while changing lanes, standing or in reverse.
  The offset 0.6 s ahead is used (the speed across the ruts), so the wheel is let go on the way back to the middle: by
  the offset alone it is a spring without a damper, and the car weaves wider and wider until it leaves the ruts (with
  either sign). 0: none; below 0: the other way.
- **Ruts by the type of road** (checkbox, on by default; off: the same on every road):

  | road | cleared, snow around | under snow or slush |
  |---|---|---|
  | motorway, trunk, primary, secondary | none, not drawn either | full |
  | tertiary | a third | full |
  | residential | a third | full |
  | service roads, yards | a third | half (trodden flat) |
  | mapped as rough | full | 1.3 x the depth |

  - They stop 8 m before a junction's node (more at a wide road: 4 m past its edge), the groove running out over 6 m.
    A driveway does not break its street's ruts. On cleared smaller roads they are still drawn through, without
    pull: they cover Earth's satellite photo. A cleared main road has none at all since 2026-12-26 (they used to be
    drawn there, so a dry motorway looked rutted); the photo's own tracks may show.
  - A road up to 5 m wide (most of Earth's streets) has one pair of tracks in its middle, a car's width apart.
  - The lanes are the graph's, unless over 4.6 m wide: Earth has 6.5 m one-way carriageways with one lane, which get
    two pairs. Over 4 lanes: two ruts side by side.
- **Bends rounded:** the road graph is straight pieces; the ruts (drawn and pulling) follow a curve through each bend,
  from at most 15 m before the node to 15 m after, at most 1.2 m inside it. At a junction the roads going straight on
  are joined.
- **Ruts by the weather** (checkbox, on by default; BeamNG.Earth's road rows and weather message):
  - depth from the snow on the road: 1 cm + 80 % of the layer (Earth's depthMm), 1.5–10 cm; the pull follows it
    (a cleared road's: 2 cm). Without Earth's weather the fixed depths above.
  - thaw (air ≥ 0.5 °C, or rain above −1 °C): a snowy road's ruts turn to slush, 20 % deeper;
  - freezing rain: a snowy road's tracks under ice (packed_icy grip); in hard frost they keep the road's own grip (until
    2026-12-22 they were ice there too, at half the grip the traffic's AI planned with);
  - falling snow fills the grooves: 30 % shallower per cm/h, at most 60 %, and the rut decals paler (their materials'
    opacity, written on a change only).
- **Snow sound off the tracks** (checkbox, on by default): a tyre on the ridge between or beside the tracks plays the
  game's own loose-surface roll (snow; mud on slush) by the ridge's share under it and its speed, with the game's snow
  kick-up now and then; one loop per wheel, made at its first need.
- Decals are laid on the ground only: over objects a decal laid where a car stands is painted on the car. Earth's road
  skins lie on the ground; depth bias 0.2 (Earth: 0.05) puts the ruts over them (with less they z-fought as the camera
  moved). One whose road is over the ground (a bridge: through one of Earth's bridge decks, a low one a few decimetres over the ground too, or the graph 0.6 m over the terrain) is laid over objects, made
  only while no car is on it or gets there within 2.5 s (a car standing in it would be painted).
  The wider road's ruts draw over the narrower's (render priority by width): where a ramp joins, its ruts lie over the
  highway's and covered its tracks as the car passed. A new DecalRoad shows only ~1.4 s of game time after
  it is made (never while paused): a decal no longer wanted is hidden 2 s of game time later and reused for a new one (deleting
  DecalRoads while driving made every other one vanish for ~1 s), so what replaces it
  shows first (deleting at once, or laying decals again, left the road bare for that long). Ruts are made out to 480 m,
  past the decals' fade (420 m): one made late shows before the car is near it.
- **Bridges like the road** (checkbox, on by default). BeamNG.Earth gives bridges a condition of their own (they freeze
  first: black ice on the bridges while the road is dry); here they follow the road's. Ruts and spots are drawn on them:
  Earth's bridge meshes refuse decals (`decalType` None), so the drawn decks are set to take them (`wintergrip/bridges.lua`), and
  so is the road's own skin where Earth lays it over a deck (the local road state's tile skins); what was laid before
  the bridge streamed in is laid again.
  Snow on them too: Earth snows its road decks but leaves the bridges' asphalt bare; it gets the same packed snow layer
  (the even one), by the street's snow cover (at least 80 % under snow, 50 % in slush, 30 % on a cleared road in a
  snowy land).
- **Decal nodes** at least 1.5 m apart (a bend's nodes 0.1 m apart turned the strip askew) and over the terrain where
  the graph is up to 2 m off it.
- **Cleared roads stay asphalt** (checkbox, on by default). Until BeamNG.Earth has painted a block's full ground photo
  it shows a stand-in, and on that most of a cleared road lies under the snow of the ground: at motorway speed the full
  photo never came in time and the road turned white. While such a stand-in is on and the road under you is clear of
  snow, the block's asphalt layer takes a plain asphalt colour; the full photo, or snow on the road, puts Earth's own
  look back. All asphalt of the block changes, its small streets too. Far off, past the block, the road can still be white.
- **Even snow on Earth's snowy roads.** Earth's deck snow layer is the stock snow road texture, whose baked streaks
  (made for a one lane decal) run across the lanes on Earth's road meshes. The option swaps that layer's maps for an
  even packed snow (`deck_snow_*.png`); Earth still sets how much snow shows. Off or unloaded: Earth's maps back.
- **Status bar:** Earth's bar gets "ahead: ice 40 m" when a spot is ahead on your path (and "Cold road").
- **Where:** seeds in a fixed geographic grid (lat/lon, not game coordinates), so spots stay in the same place after
  Earth's rebases and teleports and are the same for every player. They change every 6 h (slider 1–48 h).
- Only the player's car by default; "Traffic cars feel them too" sends them to own AI cars within 250 m (the AI does
  not know about them and may slide).
- "Test" shows spots and ruts without Earth's winter (summer, stock maps): main roads cleared, small streets snowy.

## Checked in the game / open points

Unit-tested (133 tests against a copy of Earth 1.10.1-beta's own `winter.lua`, Lua 5.3) and run in BeamNG with Earth
(Nizhny Novgorod, −4 °C): the decals show over Earth's road mesh, the materials and masks load, ruts are made on the
snowy side streets, the cold dry grip is written to Earth's tables, the spots' grip reaches the tyres (BeamNG with the BeamMP mod
installed but no session: its isOwn says no to every car, so it is asked only in a session).

1. Earth's ABS fix engages only on the SNOW / ICE contact types; a wheel on an ice spot over asphalt keeps the stock
   ABS (fine for short spots, maybe not at speed).
2. No real-world friction data behind the presets: tune by feel with the multiplier and the cold loss.
3. Ruts by the type of road and the rounded bends: unit-tested and run on a saved road graph of the game, not yet looked at in the game.

## Build and tests

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1      # -> dist\winter_road_grip.zip
lua tests/test_all.lua                                   # from this folder (Lua 5.1 / LuaJIT / 5.3)
```

Install by hand: put `dist\winter_road_grip.zip` (zipped) into `%LOCALAPPDATA%\BeamNG\BeamNG.drive\current\mods`.

## Files

- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip.lua` — the extension: settings, window, tick, vehicles, status bar
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/tune.lua` — presets, writing / restoring Earth's tables, cold dry slot
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/patches.lua` — the spots (pure)
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/decals.lua` — the DecalRoads
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/bridges.lua` — Earth's bridges take decals
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/snowdeck.lua` — even snow on Earth's deck materials
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/asphalt.lua` — cleared roads asphalt under Earth's stand-in photos
- `mod/beamng_earth/lua/ge/extensions/beamngEarth/wintergrip/city.lua` — is the player in a big city
- `mod/beamng_earth/lua/vehicle/extensions/beamngEarth/wintergrip/spotGrip.lua` — per-tyre grip
- `mod/beamng_earth/art/beamngEarth/wintergrip/spots.materials.json` — the five spot materials and twelve rut materials (snow, slush, cleared; 1 to 4 lanes), the snow under
  a main road's ruts out to the verge (three more)
- `mod/beamng_earth/art/beamngEarth/wintergrip/*.png` — the textures, made by `tools/make_wintergrip_textures.py` (numpy, Pillow). The tyre prints in the ruts and the
  drifts' snow are the game's own textures (0.41, the snowy mountain map's), used where the game has them
