# European tree models — prototype set

24 original DAE models: two independent deterministic variants each of oak, maple, birch, beech,
apple, pear, sweet cherry and plum, plus two tall forest variants each of oak, maple, birch and beech.
Tall exported models are approximately 28–37 m high, with narrower, raised forest crowns; they are
regenerated from their own architecture, not scaled copies of the shorter trees.
Forest trees and low orchard vase crowns have different architecture.
These are authored visual approximations, not certified reconstructions of individual botanical species.

Each v3 model includes three mesh LODs (600 / 180 / 60 screen pixels), a generated imposter at 25,
UVs, smooth trunk normals,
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
BC5 normals. Current mesh files carry `_bark_v3` to bypass the pre-imposter shape cache.
The original detailed geometry remains unchanged; only selection thresholds and the final imposter are new.
The DAE `bb_autobillboard25` node and `.dae.asset.json` request a 256px, 16-angle engine-generated imposter
from mesh detail 2, using the same schema as installed stock oak trees. These are generated from our own
meshes/materials, not copied tree images. [Engine Forest/imposter documentation](https://documentation.beamng.com/modding/levels/level_classes/forest/).

## Licence, installed size and regional Forest selection

Original geometry and generated foliage/forest bark, including derived maps, are contributed under MIT;
orchard willow bark remains Poly Haven CC0-1.0. See [NOTICE.txt](NOTICE.txt) and the repository LICENSE.
The package includes both notices. Source PNG/WebP files are offline inputs; installed maps are DDS only.

The [installed inventory](installed-size.json) records exact sizes, hashes and all collision node names:
24 DAEs: 35,239,806 bytes; bark DDS: 17,478,820 bytes; all DDS including foliage: 21,673,476 bytes.
DAE + bark is 52,718,626 bytes; complete installed DAE + DDS art is 56,913,282 bytes (54.28 MiB).
These are disk payloads, not an estimate of runtime VRAM or engine shape-cache memory.
The small imposter JSON descriptors and the engine's locally generated imposter/cache files are additional;
the generated caches are not redistributed as stock art or counted as source DDS payload.
Collision nodes are `Colmesh_<model>-1`, with the `collision-1` detail node, matching the existing
trailing-number convention. [Three installed stock tree examples](stock-collision-convention.json)
were inspected directly (names only, no stock meshes redistributed). All 24 original files are checked automatically.

With experimental `BNE_EASTERN_TREES=on` (off by default), server/easterntrees.py uses the existing native
country border index per eligible tree. The default stays stock while field/performance review is pending.
Only UA/PL/CZ/SK rows gain `east_deciduous`, `east_oak`, `east_beech` or `east_birch` groups.
Unknown borders, other countries, conifers, winter leafless groups and far clumps keep their original groups.
Border-data identity is included in vegetation geotile revisit keys. The server never guesses a country
from a rectangular region. Without reachable regional border data the stock models stay everywhere.

The client registers catalogue names/heights without loading new meshes or textures. Only an eastern
Forest item loads the new material file and creates its TSForestItemData. Stock catalogues remain unchanged;
other regions acquire no new Forest items or new shape/texture GPU resources from this routing.
Tiny catalogue metadata is shared Lua code, so this is not a claim of literally zero additional Lua bytes.
After visiting the east the engine may retain previously loaded art in its ordinary caches; this change
does not force GPU cache eviction when crossing a border. The isolation guarantee is no new eastern loads
for a session that never draws an eastern row, not immediate reclamation of previously visited resources.
Missing installed art falls back to the stock catalogue. New meshes have wind amplitudes disabled because
authored wind weights are pending. The eight orchard models stay manual-review assets: this change does not
invent fruit-tree species evidence. Generic eastern broadleaves use an authored visual mix of four profiles,
not a measured species distribution. Explicit oak/beech/birch groups stay within their named profiles.

See [A/B methodology and raw frame logs](perf_results/README.md) for the dense geographic Forest replay.

## Build and review

```sh
python tools/tree_textures.py fetch
python tools/tree_textures.py build
python tools/build_tree_models.py
python -m unittest discover -s tools -p test_tree_models.py
python tools/package_tree_models.py
blender --background --python tools/blender/preview_tree_models.py
blender --background --python tools/blender/preview_tree_models.py -- --tall
blender --background --python tools/blender/preview_tree_models.py -- --trunks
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

The previous v2 versions were tested in an isolated BeamNG 0.40.6.0 Smallgrid gallery: import,
material appearance, three forced visual LODs, native detail table (160 / 50 / 8 / collision -1),
24 trunk ray hits and 24 clear-offset misses. See [runtime evidence](game_results/README.md).
The automated car-impact attempt did not demonstrate a moving car and is not counted as passed.
Offline preview JPGs outside `game_results` are earlier geometry snapshots; current material evidence
is the in-game screenshots in `game_results`.

Remaining: end-to-end streamed-world field validation, automatic distance-transition evaluation;
photographic silhouette comparison; orchard-specific bark; wind weights; winter/flowering/fruit variants; additional forest/orchard species;
far imposters; country-aware placement after compatibility review of upstream vegetation PR #1545.
Offline Blender renders are checks of the exported DAE geometry and atlas UVs, not evidence of BeamNG performance.
