# European tree models — prototype set

24 original DAE models: two independent deterministic variants each of oak, maple, birch, beech,
apple, pear, sweet cherry and plum, plus two tall forest variants each of oak, maple, birch and beech.
Tall exported models are approximately 28–37 m high, with narrower, raised forest crowns; they are
regenerated from their own architecture, not scaled copies of the shorter trees.
Forest trees and low orchard vase crowns have different architecture.
These are authored visual approximations, not certified reconstructions of individual botanical species.

Each model includes three mesh LODs (160 / 50 / 8 screen pixels), UVs, smooth trunk normals,
branch-cluster cards and dedicated closed trunk collision. Foliage is non-colliding.
Continuous swept trunks have leaning / S-shaped leaders, root-collar flare and ribs, taper and oval
cross-sections. B variants (except birch) also have a second living leader. Branch origins follow the
curved centreline; transported frames and continuous arc-length UVs avoid cracks and texture resets
at bends. Collision follows both leaders (104 triangles, 160 with a fork).
Forest LOD counts: 9336–9576 / 2128–2188 / 550–574; vase orchard forms:
5606–5846 / 1282–1342 / 334–358. Pear uses the taller upright architecture.
Heights/bounds and output SHA256 are in `models.json`.

Foliage uses one original image_gen atlas, shared across all models, with separate opacity (alpha-tested,
double-sided, back-face normals inverted). It is generated artwork, not a leaf photograph or a CC0 scan.
The source atlas is preserved as `foliage_atlas.png`. It was requested as a transparent 4-by-2 sheet:
top row oak / Norway maple / silver birch / beech; bottom row apple / pear / sweet cherry / plum;
neutral summer branch clusters, no flowers, fruits, labels or ground. Generation ID:
`01a22e24-bcde-7bf3-9bcf-5f0aafcace00`. The image was resampled from 1774x887 to 2048x1024
only to meet compressed GPU texture dimensions; this does not add photographed detail.

Oak, maple, birch and beech now use separate artistic bark materials from `bark_atlas.png` (image_gen,
output `exec-15ccc446-280f-4d97-bab3-7a903054aa6f.png`). Each 627px quadrant of the 1254px source
is downsampled to 512px for GPU compression; no added-resolution claim is made. The authored looks
include oak fissures, finer maple plates, pale peeling birch and smoother grey beech.
Normals and roughness are estimates derived from the colour image, not measured PBR scans.
Trunk geometry also has local swellings and small irregularities beyond its main bends and root collar.

Orchard prototypes still share Poly Haven's temporary `bark_willow` (CC0, Dario Barresi / Dimitrios Savva).
Seventeen maps use the existing install-time DDS source pipeline: BC7 sRGB colour, BC4 opacity/roughness,
BC5 normals. Mesh files carry `_bark_v2` so a running engine cannot reuse the previous material bindings.

## Build and review

```sh
python tools/tree_textures.py fetch
python tools/tree_textures.py build
python tools/build_tree_models.py
python -m unittest discover -s tools -p test_tree_models.py
python tools/package_tree_models.py
D:/blender-4.5/blender.exe --background --python tools/blender/preview_tree_models.py
D:/blender-4.5/blender.exe --background --python tools/blender/preview_tree_models.py -- --tall
D:/blender-4.5/blender.exe --background --python tools/blender/preview_tree_models.py -- --trunks
```

Standalone ZIP: `dist/beamng_europe_tree_models_prototype.zip`. This contains assets and an explicit gallery
helper, not an automatic forest replacement. Review in a separate BeamNG profile on a large flat area.
After loading a level, run in the GE Lua console:

```lua
require('beamngEarth/treegallery').spawn(getPlayerVehicle(0):getPosition() + vec3(0, 20, 0))
```

The 24-model gallery covers about 100x140 metres on flat ground. It uses the explicit origin's height and does not
sample terrain, teleport the car or alter the streamed forest. Remove the gallery with:

```lua
require('beamngEarth/treegallery').clear()
```

## Remaining work

The 24 TSStatic models have been tested in an isolated BeamNG 0.40.6.0 Smallgrid gallery: import,
material appearance, three forced visual LODs, native detail table (160 / 50 / 8 / collision -1),
24 trunk ray hits and 24 clear-offset misses. See [runtime evidence](game_results/README.md).
The automated car-impact attempt did not demonstrate a moving car and is not counted as passed.
Offline preview JPGs outside `game_results` are earlier geometry snapshots; current material evidence
is the in-game screenshots in `game_results`.

Remaining: streamed Forest integration, automatic distance-transition/performance evaluation;
photographic silhouette comparison; orchard-specific bark; wind weights; winter/flowering/fruit variants; additional forest/orchard species;
far imposters; country-aware placement after compatibility review of upstream vegetation PR #1545.
Offline Blender renders are checks of the exported DAE geometry and atlas UVs, not evidence of BeamNG performance.
