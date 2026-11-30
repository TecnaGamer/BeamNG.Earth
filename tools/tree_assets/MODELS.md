# European tree models — prototype set

16 original DAE models: two independent deterministic variants each of oak, maple, birch, beech,
apple, pear, sweet cherry and plum. Forest trees and low orchard vase crowns have different architecture.
These are authored visual approximations, not certified reconstructions of individual botanical species.

Each model includes three mesh LODs (160 / 50 / 8 screen pixels), UVs, smooth trunk normals,
branch-cluster cards and a dedicated closed trunk collision (60 triangles). Foliage is non-colliding.
Forest LOD triangle counts: 9060 / 2104 / 566; vase orchard forms: 5330 / 1258 / 350.
Pear uses the taller upright architecture. Heights/bounds and output SHA256 are in `models.json`.

Foliage uses one original image_gen atlas, shared across all models, with separate opacity (alpha-tested,
double-sided, back-face normals inverted). It is generated artwork, not a leaf photograph or a CC0 scan.
The source atlas is preserved as `foliage_atlas.png`. It was requested as a transparent 4-by-2 sheet:
top row oak / Norway maple / silver birch / beech; bottom row apple / pear / sweet cherry / plum;
neutral summer branch clusters, no flowers, fruits, labels or ground. Generation ID:
`01a22e24-bcde-7bf3-9bcf-5f0aafcace00`. The image was resampled from 1774x887 to 2048x1024
only to meet compressed GPU texture dimensions; this does not add photographed detail.

The shared temporary bark is Poly Haven's `bark_willow` (CC0, Dario Barresi / Dimitrios Savva),
with real source colour, DirectX normal and roughness. It must be replaced with dedicated bark for
each species before calling the complete tree species-accurate. Five maps use the existing install-time
DDS source pipeline: BC7 sRGB foliage/bark colour, BC4 opacity/roughness, BC5 bark normals.

## Build and review

```sh
python tools/tree_textures.py fetch
python tools/tree_textures.py build
python tools/build_tree_models.py
python -m unittest discover -s tools -p test_tree_models.py
python tools/package_tree_models.py
D:/blender-4.5/blender.exe --background --python tools/blender/preview_tree_models.py
```

Standalone ZIP: `dist/beamng_europe_tree_models_prototype.zip`. This contains assets and an explicit gallery
helper, not an automatic forest replacement. Review in a separate BeamNG profile on a large flat area.
After loading a level, run in the GE Lua console:

```lua
require('beamngEarth/treegallery').spawn(getPlayerVehicle(0):getPosition() + vec3(0, 20, 0))
```

The gallery covers about 80x70 metres on flat ground. It uses the explicit origin's height and does not
sample terrain, teleport the car or alter the streamed forest. Remove the gallery with:

```lua
require('beamngEarth/treegallery').clear()
```

## Remaining work

In-game import, lighting, collision and LOD-transition checks; photographic silhouette comparison;
species-specific bark; wind weights; winter/flowering/fruit variants; additional forest/orchard species;
far imposters; country-aware placement after compatibility review of upstream vegetation PR #1545.
Offline Blender renders are checks of the exported DAE geometry and atlas UVs, not evidence of BeamNG performance.
