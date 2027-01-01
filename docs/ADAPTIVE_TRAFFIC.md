# Adaptive traffic and junction priority

From ProxyFirewall202's PR #728 ("Adaptive Traffic Density and AI Safety Improvements") and the three commits on
PR #773's head that did not come in with its merge (22ba0aee, c15f1ecf, 5e9988bf), ported onto dev on 2026-11-10.
Both parts are off by default: neither has been checked in game yet.

## Population target (setting "Adaptive traffic amount", off by default)

`server/traffic.py` combines a smooth nearest-settlement curve with drivable-road length sampled inside a 750 m radius.
The settlement catalogue is the bundled Natural Earth populated-place layer in `maplayers.js` (`server/settlements.py`,
no network); its scalerank is only a coarse settlement-size proxy. Road density, built-up share, functional road class,
and mapped lane count contribute to the target:
- **Road functional class multipliers**: `motorway` ($2.0\times$), `trunk` ($1.6\times$), `primary` ($1.3\times$), `secondary` ($1.0\times$),
  `tertiary` ($0.75\times$), `residential`/`unclassified` ($0.40\times$), `living_street` ($0.15\times$), `service` ($0.10\times$),
  and `track` ($0.02\times$).
- **Links / ramps**: Ramps and slip roads (`link=True` / `*_link`) are kept at $1.0\times$ without mainline or divided boosts.
- **Lane scaling**: Scaled sublinearly with resolved lane count ($\sqrt{\text{lanes} / 2.0}$ per carriageway).
- **Divided carriageways**: Trunk/primary/secondary divided carriageways retain a minimum $1.5\times\text{--}1.8\times$ capacity multiplier.
- **Deterministic nearby aggregation**: `_traffic_profile` sorts eligible nearby roads (within `NEAR_ROAD_M = 100 m`) by feature ID and
  aggregates capacity using deterministic proximity-, length-, and capacity-weighted summation so an overpass over a service road or
  tie ordering never skews the profile.
Tracks and busways do not count as traffic roads. When the settlement catalogue or player coordinates are unavailable,
the model falls back to the mapped road network.

`navgraph.build` attaches the profile to every graph as `trafficProfile` (one vectorised numpy pass over the roads near
the graph's centre, a few ms per graph, built every 400 m in the navgraph worker thread). The edges are unchanged.

A road OpenStreetMap tags `smoothness=bad` or worse (`very_bad`, `horrible`, `very_horrible`, `impassable`) carries a
rough-road flag on its graph edges (`navgraph.ROUGH_SMOOTHNESS`, the edge's 11th field); its speed target is unchanged.
The speeding traffic (`speeding.lua`) keeps to the limit there instead of its habit over it (`navgraph.speedProfileAt`).

In the game (`navgraph.lua`, `M.ADAPTIVE`, Settings > World > Adaptive traffic amount) the stock traffic's active
amount (`gameplay_traffic.setActiveAmount`) moves toward the profile's target by one car at most every 5 s, modulated
by the local diurnal time curve (`M.timeFactor()` from `distanttraffic.lua`'s 24-hour cycle: morning/evening rush peak vs
quiet night lull), never above the player's own amount (the ceiling found before it was touched, or the cars spawned). After
a teleport the new place's amount is set at once instead of the old one. It waits while the pool is held for a teleport
and while an occupied traffic car is protected; an amount changed by someone else (the radial menu, the game's UI) becomes
the player's amount, a ceiling of 0 (traffic toggled off) is left alone, and switching the setting off puts the player's
amount back. The check runs once a second. `beamngEarth_core.status().trafficAdaptive` shows the state.

## Junction priority (BNE_PRIORITY_STOPS=on, off by default)

At unsignalised junctions the roads are ranked trunk > primary > secondary > tertiary > unclassified > residential >
living street. The road through the junction is its two highest-ranked arms (so a road whose class changes there does
not stop); every lower arm coming in gets a stop sign, a stop line and an AI stop, in the country too, and the AI
graph's approach edges carry the same order in their drivability (the stock AI gives way on the lower one; the road
through comes in 2 m/s slower). Mapped signals take precedence; with no infrastructure data the hierarchy wins over
guessed signals. Sweden keeps its own rules, Germany's junction kernel its junctions. Junctions with a link or a
motorway (ramps and merges), and arms of service roads, driveways and tracks, are left as before.

One fix from the PR is on for everyone: no stop sign stands on a one-way arm that only leaves a junction.

## Mapped stop and give-way nodes, the United States (on for everyone)

In the US the junction signs are the map's. OpenStreetMap's `highway=stop` and `highway=give_way` nodes
(Overture's `base/infrastructure` transportation layer, read as `secrossings.nodes`) decide the junction, in the road
tiles' props and in the AI, through the shared `furniture.junction_controls` / `furniture.mapped_priority_arms`. A
mapped stop is the AI's stop controller (`navgraph._signals`); a mapped give-way is an edge-priority step instead (the
AI's `navgraph._mapped_give_way`): the giving-way approach's incoming edge comes in `DE_YIELD_STEP` below the
junction's other arms, so the stock AI yields there without a stop, as the German 205 does. Which arms a node stands on
comes from the node's own tags and the arms' geometry: a node within `MAPPED_JUNCTION_M` of the junction stops every
incoming arm on `stop=all` or with no `stop` tag, the minor-class arms on `stop=minor` and the major-class ones on
`stop=major`, and a `highway=give_way` node there yields on every incoming arm; none of the arms such a node picks is
a short link (`furniture._stop_link_check`: the median of a divided road, whose sign belongs at the junction the link
runs to), though a stop node mapped on the link itself, away from the junction, keeps its sign; a node farther out
belongs to the one arm it is closest to sideways and stands there alone. The `direction` tag picks the travel
direction it governs, using Overture's own node order (an arm the junction ends comes in with its way's forward, one
from the junction's start with the backward): `forward` / `backward` keep only that approach, `both` each approach of
the way the node names - the arm it lies on and its collinear opposite - and no tag keeps the position rule. At a node
within `MAPPED_JUNCTION_M` of the junction, `direction=both` is ignored and the `stop` tag alone picks the arms (a node
at the junction lies on too little of any way for `both` to name one). The class rule's own signs stand only where it
admits the junction by itself (three or more arms and in
town, a mapped signal, a ring, or the road-class right of way), so no sign OpenStreetMap does not have appears at a
junction a mapped sign alone lets through. One sign stands an approach (a mapped sign on an arm the class rule also
signs does not duplicate it, cf. PR #1760), a mapped traffic signal still wins, and a mapped junction is not dropped
for being rural or small (the road tiles' gate and the AI's arm-count gate let a mapped sign through, down to a
two-arm junction - a split / divided approach or a mapped vertex with no cross street). The United States is the only
country this applies to (`MAPPED_PRIORITY_COUNTRIES`): the Nordics' and Germany's junctions keep their own rules, and
elsewhere the class guesses stand as before.

### US stop station (one station for sign, line and AI stop)

Every US stop-controlled approach has one shared stop-line station `S`, in metres along the approach from the
junction centre, computed by `furniture.us_stop_station`: a mapped `highway=stop` node along the arm
(`furniture._mapped_along`, not a junction-only all-way node) clamps to MUTCD 3B.19 - no marked crosswalk: the line
2.5-9.1 m from the widest crossed road's edge (a mapped node closer than 2.5 m to the edge takes the default) and the
sign at most 15.2 m (50 ft); marked crosswalk: the line at least 1.2 m (4 ft) before the crosswalk's driver-side edge
(no 30 ft line cap, the 50 ft sign cap still holds); no mapped node but a marked crosswalk: the line at the
crosswalk's driver-side edge + 1.2 m; neither: the default 4.5 m from the widest edge. The existing stop line sits at
`S` (moved, never added where there was none; duplicate lines on one arm from `BNE_NODE_MARKINGS` collapse), the stop
sign at `S + 0.5 m` behind the line (kerb side, existing obstacle/clearance search), and the AI stop point at
`S + 2.7 m` (0.5 m sign back + 2.2 m observed stock-AI front overrun) on the same kerb half-lane as before.
On a street that bends near the junction, both the sign and the AI stop follow the approach's own centreline
polyline: `furniture.arm_station_pose` walks the arm's road piece to the station by arc length, and the kerb-side
offset (`spec.width / 2` for the sign search, `spec.width / 4` for the AI) is taken from the local tangent there; the
sign's yaw also turns to that tangent. Straight approaches keep the old junction-ray result exactly (the straight
case returns the junction point + arm unit vector * station). The line goes with them: `furniture.us_align_stop_lines`
moves the stop line `junctions.find` painted to the same station, and on a bend turns it square to the street there.
`furniture.painted_crosswalks` calls `junctions.find` once for the road list the road tiles draw, so the line, sign
and AI use the same painted crosswalk geometry: `roads.build_tile` computes the stations from its crosswalk and
priority rows and passes them to `furniture.place`; `navgraph.build` derives the same painted crosswalks itself and
passes them to `_signals`. A sidewalk's connector on the approach with no painted crosswalk moves nothing: the sign and
the line could not follow it. A crosswalk (or stop line) belongs to a junction when it was painted for it
(`furniture.StopPaint`: the stop line lies just past its crosswalk), else when it is on that junction's half of the
road piece (`furniture._paint_across`), so a crosswalk at the other end of a short street does not move this end's line,
sign or car; and `roads.build_tile` passes its road-near box to `furniture.us_stop_stations`, so a tile does not
compute a station from a partial set of arms for a junction outside that box (the road tiles and navgraph then agree on
the same painted crosswalk and station). The stock `signStop` 4-way search walks 20 m from the junction (`getControlledBranches`), not
from the road edge: `furniture.us_stop_ai_station` keeps the AI point within 19.5 m from the junction where
`S + 2.2 m <= 19.5 m`, i.e. where the front bumper can still stay behind the line; when a painted crosswalk or a
very wide no-crosswalk road pushes `S` past 17.3 m from the junction, the MUTCD edge minimum and the crosswalk gap
win and the point stays at `S + 2.7` behind the line/crosswalk even if it is past 20 m (stock action 3 still stops
there; the `getControlledBranches` 20 m search does not reach the junction's other stop legs, so all-way-stop
coordination can be missed at those wide-road stops). On a short road piece the line stays 1 m and the AI point 3 m
before its end, but the line never nearer than 2.5 m from the crossed road's edge, and the AI point never before the
line; a sign with no clear place behind the line is searched from the edge as before. US stop signal entries are marked `calibrated`, so Traffic
Driver Styles' `sighook.moved()` does not apply its 3 m `STOP_BACK_M` shift to them (no double compensation); traffic
lights and non-US stops keep that shift. Other countries, give-way signs and traffic lights are unchanged.

A roundabout is decided by its ring rule, not the class rule: its entries (the incoming arms off the ring) give way,
and none of the ring's own arms carries a sign. In the US a mapped `highway=stop` node on an incoming arm that is not
part of the ring stops there instead of giving way (the map's own sign); a mapped sign never stands on a ring's own arm.

The AI and the visible signs read the same list, with one existing difference kept: the AI places no stop controller
where the approach comes from another graph connector under `SHORT_APPROACH_M` (15 m) away (`navgraph._signals`:
offset streets split one intersection into connectors metres apart, and a car that had stopped at the first node met
the next stop line behind it). So the AI does not stop at every visible sign. That is existing behavior and is not
changed here; elsewhere the two agree, both reading the same short-link guard (`furniture._stop_link_check`).

`tools/mapped_stops_scale.py` is the programmatic check: it samples US map cells
(urban and rural), decides every junction with `furniture.junction_controls`, and compares the result against an
expected answer derived from the map's own tags and the arms' geometry (not from the implementation's own mapped-node
helper, so a defect the two would share cannot hide), two-arm junctions included. It reports distinct mapped
approaches, matched (true positives), missing mapped approaches (false negatives), extra controls (a sign the map does
not map and the class rule would not stand), of those wrong-approach placements (a node's geometry holds the arm but
its direction tag does not name it), signal overrides, precision and recall. It exits non-zero on a missing mapped
approach or an extra control. Run it from the clone root: `../.venv/bin/python tools/mapped_stops_scale.py`.

## Left out, and why

- **Per-driver speed deck** (15 slightly over the limit, 4 near it, 1 faster): dev's `speeding.lua` (2026-11-09) gives
  every traffic car a habit from its country's profile through the same `ai.setSpeed`; two systems would fight.
- **Spawn-speed impulse after respawns**: in dev since PR #773's merge (`navgraph.lua` launch, with a 0.4 s delay
  instead of 0.12 s after a respawn once read 63,000 mph).
- **Freeway lane preference at spawn** (`ai.laneChange` once by speed profile): the AI's later plan nodes come back in
  its own lane (as `overtake.lua` found), so a one-time shift does not hold; dev's `overtake.lua` passes slower cars.
- **650 m route halo for large blocks and the 1800 m server window**: the same as `HALO_M` / `FAST_HALO_M`, which are
  off for their measured frame cost (87.9 / 84.5 fps against 92.8 / 88.2 without, 2026-11-06); the signal clipping to
  the physical block only matters with a halo.
- **Appended edge metadata** (legal speed, class, divided, built-up): only the speed deck and the lane preference read
  it; it would add ~25 bytes to every edge of every graph the game decodes.

## Validation

`server/tests`: test_traffic, test_settlements, test_navgraph (the profile, priority stops in the graph, and the
mapped give-way's edge step through the graph), test_european_traffic (PriorityStops), test_furniture,
test_mapped_stops_us (the US mapped stop/give-way nodes, real Overture fixtures of the reported junctions, props and
AI, and a two-arm junction's prop and AI admission). `mod/tests/test_navgraph.lua`: the amount's steps
against a stubbed `gameplay_traffic` (cap, toggled off, changed by the player, back off). The scale check is
`tools/mapped_stops_scale.py`. Not yet in game: the stock pool's response to `setActiveAmount` while driving, and
how the priority stops look and drive.
