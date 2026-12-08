# Geographic Forest replay — A/B/B/A

BeamNG.drive 0.40.6.0.312033, Direct3D 12, bindless and GPU-driven multi-draw enabled.
1600×900 window, High preset; Ryzen 7 7700, RTX 4070 SUPER, approximately 64 GiB RAM.
Raw hardware/driver values are in [hardware.json](hardware.json).

The main game was closed with the user's explicit permission before these four runs. Only the isolated
review game remained open. These results describe this single-game replay, not full-world release acceptance.
The new regional replacement therefore remains experimental and **off by default** (`BNE_EASTERN_TREES=on`).

| Run | Forest art | Average FPS | 1% low FPS |
|---|---|---:|---:|
| A1 | Stock | 488.2 | 298.2 |
| B1 | Original v3, with imposters | 369.4 | 232.1 |
| B2 | Original v3, with imposters | 372.5 | 243.3 |
| A2 | Stock | 420.5 | 157.0 |

The mean of the v3 runs is approximately 18% below the mean of the stock runs in this replay. Stock A1/A2
also varies materially, particularly the 1% low, so treat the range as part of the evidence rather than
attributing every difference to the art. This is a remaining average-FPS regression, not a claim of
performance parity. Close-range meshes remain the original detailed geometry. The v3 thresholds are
600 / 180 / 60, followed by an engine-generated imposter at 25; previous v2 thresholds were 160 / 50 / 8,
without an imposter. Further optimization and a clean streamed-world field run remain necessary.

## Place and what is held constant

The fixture comes from an existing `vegetation/v30+parks/2026-11-18.0/8893/5549.npz` cache cell.
Its centre is **50.1026728457, 15.4073868193**, Czechia. The densest 400 m grid square among 223 cached
candidate cells contains **3,968 broadleaf tree rows**. These are generated vegetation positions/heights,
not individually surveyed trees or identified species. [Source bounds and fixture hash](forest-input.json).

The replay preserves each row's XY, height, yaw and rank and sampled DEM root elevations (245.59–250 m).
It translates the ENU frame to an empty Smallgrid area. **The ground mesh is still the flat Smallgrid plane**;
root elevations are not a reconstructed terrain surface. The screenshot is a controlled art comparison,
not a rendered reconstruction of that Czech landscape. No roads, buildings, imagery or network streaming
are included. The camera is fixed at a 65° field of view. Density/thinning/collision settings are the same.
There is a stationary default vehicle elsewhere on Smallgrid; no vehicle-impact claim is made.

Both variants pass the recorded rows through the production `trees.onRows` / `trees.update` Forest path.
Only the wire group changes, `deciduous` → `east_deciduous`; this is not thousands of TSStatic objects.
Before timing, every Forest item's actual mesh path is checked: A has zero eastern shapes and B has exactly
3,968 eastern shapes. The per-run `shapes-*.json` files record this, including v3 resource paths.
Country routing itself is tested separately in `server/tests/test_easterntrees.py`; this replay deliberately
feeds an already-selected eastern wire group rather than running a world server or claiming a species survey.

## Measurement

Order A/B/B/A, 30 seconds per sample, 10 seconds of warmup after all items settle, then a screenshot and
two additional seconds before timing. Collision is rebuilt before warmup. Background/foreground FPS limits
and VSync are disabled in this isolated profile during the test and restored afterwards. The UI is hidden
equally in both cases and restored, along with the orbit camera, at the end. The game remains open.

A high-resolution wall timer records consecutive `onPreRender` intervals. No polling takes place during
the 30-second sample. Average FPS = frame count / elapsed wall seconds. **1% low** = reciprocal of the mean
of the slowest floor(N×0.01) frame intervals. Raw frame intervals, including first/last boundary overhead,
remain in `forest-perf-*.json`; no outliers are removed. A sample is rejected if the engine log contains a
Lua exception during its timed interval. All four reported runs have 3,968 items, zero pending and zero tree errors.

Early runs with a second game open, the 30 FPS background cap, a bad test-adapter argument or wrong wire group
were discarded; they are not the results in this table. The engine Lua VM was reloaded before the valid tests.

## Reproduce

Build the asset package following `../MODELS.md`, then:

```sh
python tools/launch_tree_review.py --game "PATH/TO/BeamNG.drive.x64.exe"
python tools/benchmark_tree_forest.py --duration 30
python tools/audit_tree_runtime.py
```

Use `--profile PATH` consistently to select a different dedicated review profile. Never select the normal
player profile. The replay fixture is already included; no private cache is needed to repeat the comparison.
The launcher creates a separate local-file review bridge, not a listening network service. For a clean
performance run, close other GPU-heavy programs first. Results are written back into this directory.

## Data provenance and captures

The original tree art is MIT with the CC0 orchard-bark exception in `../NOTICE.txt`. That art licence does
not relicense input geographic datasets. The fixture is a derived vegetation-pipeline sample: canopy-height
source attribution is Meta and World Resources Institute (WRI), High Resolution Canopy Height Maps, CC BY 4.0;
mapped land/placement inputs are credited to Overture Maps / © OpenStreetMap contributors; terrain sampling
uses the project's Mapterhorn/Copernicus pipeline. Existing source-specific terms remain as recorded in the
repository CREDITS.md. No proprietary aerial imagery or stock tree textures are redistributed here.

- [Stock capture](forest-stock.png)
- [Original v3 capture](forest-east.png)
- [Raw summary](summary.json)
- [All v3 engine shape tables](v3-engine-shapes.json)
- [Restored isolated-profile settings](post-run-settings.json)

Auditing all 24 v3 shapes also generated 48 local imposter DDS cache files, totalling **67,115,520 bytes**.
These are additional local cache files, separate from the shipped 56,913,282-byte DAE + DDS payload;
they are generated from the original art by the engine and are not shipped in Git or the asset ZIP.
[Cache inventory and dimensions](generated-imposter-cache.json). This disk size is not measured VRAM.
