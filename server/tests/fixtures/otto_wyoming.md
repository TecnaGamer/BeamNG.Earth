Offline geographic replay for I-80 over Otto Road, Wyoming

Location: 41.10022, -105.06194; primary map cell 14/3410/6136.
Captured 2026-10-26 from the local server's existing download cache, with
generated road/revisit and grading-plan caches bypassed.

`otto_wyoming.npz` contains 13 real road cells from Overture release
2026-09-23.1 (mapdata v2, roads.6), including the joined interchange ramps.
The two affected motorway feature IDs are
`a4ce4242-6c0c-4f09-af3f-4ef16198fae5` and
`c055323a-f109-486c-9a9d-ad07f216b366`. Span lengths are 34.549 m and
31.391 m. Road geometry attribution: Overture Maps Foundation; underlying
OpenStreetMap contributors (see the project's CREDITS.md).

The fixture also contains point samples returned by the project's Dem.sample
pipeline at zoom 16, using its cached geographic elevation tiles. These are
input elevations, before road grading, not expected/solved bridge profiles.
Sample keys are integer nanodegrees and zoom relative to sample_origin;
this keeps submillimetre coordinate precision without large tile images.
73 samples along Otto Road and the ramps were added on 2026-10-27 from the same pipeline (the
underpass depth now read from the ground along the road; the captured ones matched it within 0.03 mm).
273 samples were added on 2026-12-16 from the same pipeline (Dem.sample, zoom 16, Mapterhorn release
0.0.13, a scratch download cache): today's road plans ask at points 18-233 m from the bridge that the
capture never asked for (2.0e-5 to 8.2e-4 degrees from the nearest captured key; the first one met is a
cutting probe, grading._add_cuts / earthfast sharp_probes). The same pipeline reproduced 200 random captured samples
within 0.02 mm.
The replay fails on a sample it has not captured instead of interpolating
invented terrain or fetching data. Source pipeline: Mapterhorn terrain,
with the project's normal fallback/filtering behavior (server/dem.py).

Re-taken whole on 2026-12-18 (#770): the 3D solve's blocks read the map cells their box reaches, kilometres past the
13 cells above, and the build's deck-ground probe reads DEM points the 1.7.0 planner never asked for. Overture release
2026-09-23.1 is no longer published, so the re-take is on release 2026-11-18.0. The I-80 decks' features and their
end points are the same; their lines carry more vertices, and 3 of the primary cell's 19 roads are gone. The fixture
now holds the 37 cells and the 366,644 z16 DEM points the build asks for, read through the same Dem.sample pipeline
from the local cache and the network. The cells were read back through the fixture's own arrays during the capture
(object columns as text, "" for None), so the replay asks exactly what the capture read. lower_xy, footprint_xy and
approach*.xy are kept as they were. approach*.z is re-derived by its rule: the build's ground at those points, the
motorway approaches the correction leaves unchanged.

lower_xy and footprint_xy cover Otto Road at roughly 1 m spacing, including
both carriageway edges. approach*.xy/z preserve the original I-80 physical
approach samples, which the correction must leave unchanged. All grading,
bridge solving, chunk generation, surfaces, barriers, and collision geometry
are recalculated by test_otto_bridge.py.

Before correction, usable crossing-corridor headroom was 4.35 / 4.73 m;
the capped clearance floor produced 6% bridge grades and grade reversals
of 10.25 / 6.29 percentage points. This fixture exercises the short-span
and connected-underpass conditions absent from the synthetic long-span tests.
