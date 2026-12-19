# Wide road regression corpus

[places.json](places.json) lists public roads with coordinates, region, type tags and rationale. Add player reports only to the private JSON array at `~/bnge-tests/widecorpus/places_private.json`. Results and images stay outside Git.

Verify new pins against a 260 m aerial and street photos. A nearby access road can produce valid lane samples while the intended structure lies outside the tile.

## Run

From the repository root on Linux, use the server Python environment, shipped native module, C++17 compiler and GNU coreutils.

```sh
nice -n 10 python3 tools/widecorpus/run.py --run nightly --jobs 3 --bisect
nice -n 10 python3 tools/widecorpus/run.py --run smoke --places london-oxford-circus,brno-moravske-namesti
nice -n 10 python3 tools/widecorpus/run.py --run sidewalks --switch BNE_SIDEWALK_V2 --places london-oxford-circus
nice -n 10 python3 tools/widecorpus/compare.py --run nightly --expect-catalog all --gate
```

Default runs compare standard roads to all 17 Revamped switches. `--extra FILE` adds a JSON array of places kept outside Git (the bridge study's 30 sites: `~/bnge-tests/roadsys/study_places.json`); the manifest records the file so `compare.py` finds them. `--switch` tests one at its Revamped value. `--public-only` omits private places. Repeat the same command to resume. Use different run names for different selections. The runner locks scratch, limits affinity to half the available CPUs and runs at nice 10 or lower scheduling priority.

The default 30 m radius selects intersecting zoom-17 geotiles. Each whole tile is measured. Production `blockworker.roads_geo` emits the meshes and their placement variants. `blockworker.build` emits physics terrain. Builds use local DEM precision, traffic rules, mesh roads and sidewalks. Buildings and gas station props are disabled.

Cold builds warm both configurations through production per-host limits. Each measured build or switch trial runs offline in a fresh process with a private copy of the raw inputs. The cache at `~/bnge-tests/widecorpus/cache` evicts inactive snapshots near 27 GB, favours the ten regression leaders and guards in-flight work near 39 GB.

The first 193-place sweep took about seven hours, including anchor corrections and an interruption. With early trials and retained snapshots, the top-ten switch results finished another 28 minutes after the last successful pair. Across 150 uninterrupted cold pairs on the shared PC, median wall time was 2.7 minutes and the 90th percentile was 7.4 minutes, including downloads, warmups and scans. The runner flags 40 minutes without a finished terrain block. Switch trials and broker queuing add time. Per-tile build seconds measure the production road call.

Under `~/bnge-tests/widecorpus/runs/RUN/`, the manifest identifies code, selection and settings. Per-place JSON records input hashes and measurements. `progress.json` tracks the sweep. `comparison.md` and `comparison.json` give ranks and deltas. Failed builds retain logs. With `--bisect`, a production exception is replayed offline alongside a passing default. Repeat a crash investigation with `nice -n 10 python3 tools/widecorpus/failures.py --run nightly --places ID`. Its trials and failed tile are under `failures/ID/`.

## Measurements

| Check | What is counted |
|---|---|
| Collision | The codex-snag scanner finds shared or partially shared mesh edges with vertical discontinuities of (1,5], (5,20], (20,50] and >50 mm. In-lane steps exceed 20 mm and sit at least 0.75 m inside a mapped ground road. |
| Overlap and holes | Triangle overlap within 5 cm, including collider–terrain contacts, overlap with an in-lane centroid and visual base-layer overlap. Mapped lane samples lacking physical support count as holes. |
| Pavement and terrain | Upward-facing road triangle centres >10 cm above or >2 cm below the alternating-diagonal physics terrain, excluding deck surfaces. Paved ground lanes should hit pavement in the terrain material map. Source lines use the game's OSM-derived Overture transportation data. |
| Kerbs, outlines and paint | Steep kerb faces, exposed height >22 cm, overhangs and in-lane lips. Road and sidewalk outlines are checked for self-crossings, angles <15° and edges <2 cm. Marking components under 0.015 m² are counted after a 1 mm vertex weld. |
| Ride and structures | Lane profiles at 2 m stations measure grades >15%, crossfall changes >5 percentage points and vertical acceleration >0.5 g at 30/50/70 mph. Under-deck clearance <4 m and sampled deck ends with >5 cm steps are counted. These are geometric ride estimates. |
| M0 audit (`native/roadsys` audit.rs, the road rewrite's checks: bridgerewrite/DESIGN.md section 10) | On 0.5 m cells inside the mapped lanes (half width less 0.5 m): `double_owner_m2` (two colliders, or a collider and the terrain, within 5 cm), `envelope_intrusion_m2` (a collider other than the drivable surface within 4.5 m above a lane; by kind), `envelope_overhead_m2` (structure parts at least 1 m up), `opening_blocked_m2` (under a structure, less than 2.5 m open), `pier_in_face_m2` (a tall structure face within 1.5 m of a lower lane), `parapet_in_cw_m` (a barrier or parapet wall across a lane at its level), `clearance_short_cells` (to the lowest part overhead, under the floor of the class of the lane below: 4.0 m for `service` and `track`, else 4.25 m; ground lanes only; audit version 10: `clearance_relieved_cells` the 4.0 m lanes' cells in [4.0, 4.25) m, `clearance_short_cells_lowfloor` theirs under 4.0 m; bridge and tunnel lanes are not scored by class), `clearance_excess_cells` (road to road > 7.6 m) and `road_to_road_max_p50_m`. On the free edges of colliding tops where a lane crosses them: `handover_lip_*` (the step to the terrain or the next collider within 15 cm, 0.25 m samples; kerbs excluded). `tcracks_*` (a vertex of another piece inside a free edge), `folds_in_lane`, `zero_area_in_lane`, `edge_max_m`. |
| Cost and coverage | Triangles and material primitives in generated road, walk, structure and rail meshes (estimated draw calls before engine batching). Counts exclude instanced props. Also recorded are build seconds, lane and pavement samples, deck ends, source faults and lidar waits. Zero observations give no evidence for that check. |

[Score weights](compare.py) rank worsening and improving changes separately, tile by tile. Buried or elevated triangle-centre counts and outline counts depend on tessellation. Compare them with geometry cost and images. `--bisect` investigates the worst ten places, confirmed crashes first. For geometry it tests switches that reproduce at least 80% of the largest weighted tile/check increase, then removes the sufficient set from the full bundle. See each place’s `attribution.json`.

## Matched visual review

```sh
nice -n 10 python3 tools/widecorpus/visuals.py plan --run nightly --worst 3
nice -n 10 python3 tools/widecorpus/visuals.py submit --run nightly
nice -n 10 python3 tools/widecorpus/visuals.py sheets --run nightly
```

Build both native binaries before submission. Each PC request uses matched cameras, an overview, a regional aerial and up to three photo positions. The corrected broker forces unrequested experiments off. Replan older requests. Add `--without BNE_ROADSURF_V3` for a matched removal test. For controls, plan with `--set controls --places ID` and use the same set for submission and sheets. Run `sheets` after the receipts arrive. It validates the cameras, switch settings and returned images before including them in the report. Retry a failed or partial capture with `submit --retry-failed`. Use `plan --allow-incomplete` for a labelled provisional ranking. If buildings obscure an overview, use `plan --set overhead --overhead-only --places ID` and submit that set for an additional centred, downward view.

## Proposed gate

Run a mixed smoke subset per change and the full corpus nightly. Use `--expect-catalog all` to require every current public and private entry, or `--expect-catalog public` for an all-public nightly. Preserve an accepted run. Compare each configuration across revisions with `compare.py --run candidate --against accepted --gate`. Measurement definitions, places, radius, settings and source hashes must match. For changed source data, repeat the affected subset on both checkouts while the same snapshot is retained.

A requested geometry build failure returns 2 from the runner. The comparison gate returns 2 for missing or incompatible evidence, 1 for a confirmed production crash or a tile meeting a threshold below, and 0 for a clean comparison.

| Change on one tile | Hold threshold |
|---|---|
| In-lane lip, kerb inside a lane, deck-end step or self-crossing | 1 new |
| M0 drivability: double owner, envelope intrusion, blocked opening or pier in a face (m²), parapet in the carriageway (m), hand-over lip > 5 mm or collider T-crack | 1 new |
| Collision edges >5 cm | 2 new |
| Unsupported lane or clearance <4 m | 3 additional stations |
| Missing pavement, grade >15%, crossfall jump >5 points, or ride >0.5 g at 50 mph | 5 additional stations per check |
| Overlap | 1 m² additional in a lane, or 3 m² additional visual base-layer overlap |
| Kerbs and markings | 3 additional overhanging faces, 5 high faces or 10 small marking fragments |
| Outline or terrain diagnostics | 25 additional acute angles or tiny edges, or 100 additional elevated or buried triangle centres |
| Coverage | >2% loss of lane or pavement stations, or increased source faults or lidar waits |
| Geometry cost | Both >50% and >10,000 additional triangles |

A collision step solely between neighbouring geotiles needs a seam test. For build time, repeat the tile three times under comparable load and hold a median increase exceeding both 25% and 2 seconds. Review the control and ranked visual sheets before acceptance. A visually confirmed loss blocks release even if the score improves.

Harness tests run with `nice -n 10 python3 -m unittest discover -s tools/widecorpus -q`.

## Sparse places

Entries tagged `sparse` (45, added 2026-11-23 for the adaptive world-generation plan's decision 2) cover places the urban, data-rich catalogue lacked: rural and very poorly mapped towns in Africa, South and Southeast Asia, South America, Central Asia and the Middle East, the Australian outback, Siberian villages, Arctic settlements, island states, gravel networks (Nordics, Canada, US) and Himalaya / Andes mountain roads. Each pin was snapped onto a drivable road of the game's own map data (Overture roads with the joined OSM tags) and checked against a 260 m aerial. Each entry's `data` note records the road under the pin and, within 500 m, the share of road length with lane, width, surface and speed tags, and the building count with its OSM share and mapped heights.

## Degradation test

`degrade_run.py` rebuilds well-mapped places with data removed in steps (`degrade.py`: D1 no width, lane, sidewalk or parking tags; D2 class only; D3 a 30 m DEM instead of lidar; D4 no building heights or roof tags; D5 footprints without tags; D6 no fine photo) and measures each step against the same place's full-data build (`degrade_metrics.py`).

```sh
chrt -i 0 python3 tools/widecorpus/degrade_run.py --run baseline --jobs 2
chrt -i 0 python3 tools/widecorpus/degrade_run.py --run baseline --report
chrt -i 0 python3 tools/widecorpus/degrade_run.py --run baseline --places ID --repeat D1,D2
chrt -i 0 python3 tools/widecorpus/degrade_views.py --run baseline --places ID --steps D1,D2
```

The default places are the auto-tuner's 40 training places. Scratch is `~/bnge-tests/j1degrade` (`WIDE_CORPUS_ROOT`): its own seeds (reflink copies of the corpus snapshots where they exist, warmed online with D0-D3), then every build offline in a fresh process from one snapshot, the decoded road layers made again through the filter. The tables (`report.md`, `report.json`) give, per step and road class, the median and p90 change of the resolved carriageway width, the painted lane count, the drawn surface edges, the road surface height, grade and ride, the buildings' eave heights, floors and roofs, the corpus checks' changes and build times. `--repeat` rebuilds a step and lists any file that differs (an A/A determinism check). The edge error against OSM's mapped road areas reads a staged `tools/build_osm_road_areas.py` build (`WIDE_AREAS_DIR`).

## Lane check

`lanecheck.py` asks whether a car can drive every lane of one site, judged on the generated map alone (no game, no physics). It builds the geotiles the site's roads cross with build.py's production pipeline, for several code states (git worktrees), offline from one snapshot of inputs, so only the code differs. Then it runs the M0 audit (`native/roadsys` audit.rs: envelope intrusions, double owners, holes, hand-over lips and in-lane steps on 0.5 m lane cells) and places every flagged cell along the site's axis. Tunnel lanes ride their traced floor and are compared with measured tunnel lines where the site has them. It works on Windows too.

```sh
python3 tools/widecorpus/lanecheck.py tiles   SITE
python3 tools/widecorpus/lanecheck.py warm    SITE --tree WORKTREE
python3 tools/widecorpus/lanecheck.py build   SITE --state A --tree WORKTREE_A
python3 tools/widecorpus/lanecheck.py probe   SITE --state A --tree WORKTREE_A
python3 tools/widecorpus/lanecheck.py measure SITE --state A
python3 tools/widecorpus/lanecheck.py report  SITE --state A --state B
```

A site is a JSON file (`sites/milchbuck.json` is one):
- `id`: lower-case letters, digits, `_` and `-`; the work folder is `~/bnge-tests/lanecheck/<id>/`;
- `lines`: `[[[lat, lon], ...], ...]`, the roads whose tiles to build;
- `axis`: `[[lat, lon(, h)], ...]`, where the distance along the site runs; with heights, the measured line the tunnel floors are compared with;
- `lanes` (optional): `[{"id", "width", "xy": [[lat, lon], ...], "level"}]`, the place's own carriageways as mapped;
- `tlm` (optional, or `LANECHECK_TLM`): a folder of swissTLM3D road-height cells from `tools/build_swisstlm.py`, copied into the site's folder and read through `BNE_ROADZ_TLM_DIR`.

`LANECHECK_AUDITOR` picks another roadsys binary than `bin/roadsys-target/release`'s. The audit's metrics carry `audit_version` (audit.rs `AUDIT_VERSION`); `compare.py` refuses to pair results measured with two versions, so re-measure the baseline after the auditor changes. The auditor refuses (exit 1, `audit input: ...` on stderr) a malformed input and one past its bounds (audit.rs, above `ORIGIN_MAX`): lanes needing over 1e7 sample cells, and grids needing over 8M bucket entries (the largest of 9216 real inputs needs 693k, 2026-12-02; at the cap a crafted input peaks near 1 GB). The bounds limit memory, not time: a crafted input inside them can still take hours (some checks are quadratic in the triangles stacked over one place), so the audit is for our own generated files, not untrusted ones.
