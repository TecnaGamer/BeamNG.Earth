# Rumble-strip audio

BeamNG.Earth plays a recorded tyre rumble while a player's tyre touches a likely longitudinal audio-tactile line marking (ATLM). The existing **Rumble strip sound** setting under World settings enables/disables the effect.

## Playback and alignment

- The field recording is louder than the previous generated cue, positioned in 3D at each tyre that reaches a candidate line, and looped for as long as the tyre remains there.
- Volume fades in on contact and fades out after leaving. A narrow contact band plus a wider release band prevents flicker at line edges.
- Outer-line placement uses a narrow trigger band about 0.2 m outside the graph's inferred road half-width. OSM road width is only an approximation of painted-line geometry; this offset avoids the prior clearly inboard trigger.
- Wheel positions are sampled about every 20 ms. If a tyre crosses a candidate line between samples, the crossing point is interpolated and the cue is held briefly so the fade can rise at highway speed.
- The game-side graph check uses wheel contact positions sampled by a small player-vehicle Lua extension; no AI or other vehicles are scanned. The contact point is the middle of the wheel's hub (between its two nodes), down by the wheel's radius.
- Each sample carries its stable wheel index. A missing node leaves a gap in the indices rather than shifting the remaining tyres. Sensor startup retries after queue failure or a missing report.
- A crossing between two samples compares the directions of the two road segments first: the sideways offset is signed by its segment's direction, and the next segment may run the opposite way.
- The sounds loop until stopped: the end of the level, unloading the mod and switching the setting off stop them at once.
- The trigger does not modify tyres, suspension, road collision or vehicle forces. It is an audio cue only.
- Controller vibration is not included. BeamNG exposes player-configured gamepad vibration/force feedback, but no supported Lua call was found for injecting a brief mod-triggered haptic pulse. The setting therefore does not claim to provide controller vibration.

## Cost

- Setting off: `rumble.update` returns at once and the vehicle sensor is unloaded.
- On, no strip road within about 12 m of the road's edge: one road lookup every 0.25 s at the car while it moves (`PROBE_S`). The sensor is stopped, so the vehicle sends nothing.
- On, near a strip road and for 1 s after it: the sensor sends one message about 50 times a second, and all tyres together look up at most one road every 0.05 s (`LOOKUP_S`, so at most 20 a second). Each tyre keeps its road segment in between and its offset is worked out from that.

`mod/tests/test_rumble_cost.lua` drives both modules at 60 fps and 30 m/s with four wheels and counts, per second (before: PR #1673 as sent):

| | Road lookups | Tables made | Messages |
|---|---|---|---|
| Off | 0 (before: 0) | 0 (150) | 0 (0) |
| On, far from strips | 3.7 (200) | 0 (1450) | 0 (50) |
| On, in the lane of a strip road | 15 (200) | 50 (1650) | 50 (50) |
| On, two tyres on the strip | 15 (200) | 50 (1750) | 50 (50) |

The tables a lookup itself makes are not in these numbers. The time in the game is not measured yet.

## Where it plays

The current heuristic covers:

- **Australia, New Zealand and the United States**.
- Motorways: the two outside boundaries of each mapped carriageway.
- Rural trunk, primary and secondary roads: outside boundaries, plus the centerline when the carriageway is undivided.
- No same-direction lane separators, ramps/links, unpaved roads, or urban non-motorway roads.

OSM does not provide a reliable global inventory for longitudinal lane-departure rumble strips. The approved [`traffic_calming=rumble_strip`](https://wiki.openstreetmap.org/wiki/Tag:traffic_calming%3Drumble_strip) tag describes transverse strips and is not used to infer centerline or edge installations. The country/road-class rules remain an approximation based on public agency guidance; actual placement varies by corridor.

References: [NSW Transport for NSW, ATLM installation direction](https://www.transport.nsw.gov.au/sites/default/files/media/documents/rww/projects/01documents/saving-lives-on-country-roads/tetd-2019-01-installation-of-audio-tactile-line-marking.pdf), [Queensland TMR Technical Note 214](https://www.tmr.qld.gov.au/_/media/busind/techstdpubs/technical-notes/road-safety/tn214.pdf?extension=pdf&hash=5D910408C15A4F5D8DBB9337171ADB54&rev=623814c229dd4564b6b3eff66b2cff45&sc_lang=en&size=5043355), [NZ Transport Agency, rumble strips](https://nzta.govt.nz/travelling-on-our-roads/safety-cameras/other-safety-infrastructure/rumble-strips), and [FHWA, rumble strip design and construction](https://highways.dot.gov/safety/rwd/keep-vehicles-road/rumble-strips/design-construction).

## Audio asset and limitations

`mod/beamng_earth/levels/beamng_earth/art/sound/rumble_strip.ogg` is a cross-faded, mono 44.1 kHz OGG conversion of the original recording created and supplied by ProxyFirewall202. Copyright and the permission scope are recorded in [`CREDITS.md`](../CREDITS.md). Playback gently fades when tyres enter and leave the marking; the loop seam is cross-faded to avoid an obvious restart or click.

This is a road-side field recording rather than a recording made inside the cabin of the player's simulated car. Placing a separate 3D emitter at each touching tyre makes the cue local to the tyre(s) at the line and audible from the cabin listener position, but the sound will still vary with the vehicle's camera/listener placement and BeamNG's audio settings. In-game validation is needed to tune the perceived level and spatial balance across vehicles.
