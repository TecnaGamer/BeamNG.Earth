# Tree texture preparation

Regional acquisition scope is tracked in [species_inventory.json](species_inventory.json): oaks, maples,
other forest/street trees and orchard/fruit trees. This is an expandable acquisition checklist, not proof
of asset availability or an exhaustive botanical list. Dedicated orchard crowns need pruning, flowering
and fruiting states; a scaled forest tree does not satisfy that requirement.

The first CC0 source set contains 20 lossless 2K PNG maps from Poly Haven:

- `pine_tree_01`, `fir_tree_01`: bark and twig diffuse, OpenGL normal, roughness, twig alpha.
- `pine_bark`, `bark_willow`: diffuse, OpenGL normal, roughness.

These are source material candidates, not confirmed scientific species or drop-in replacements for stock UVs.
No model, LOD, collision or in-game visual quality is certified by preparing these maps.

The next stage now has [24 original prototype models](MODELS.md), with an authored foliage atlas,
three mesh LODs, trunk collision and a standalone review ZIP. They are separate from the stock forest;
Orchard bark and missing seasons/wind remain explicitly recorded limitations. Forest prototypes now
have four separate bark materials and [isolated in-game test evidence](game_results/README.md).

Run from the repository root:

```sh
python tools/tree_textures.py fetch
python tools/tree_textures.py build
python tools/tree_textures.py verify
```

`sources.json` pins each upstream URL, MD5, byte size, author and CC0 licence link. `fetch` uses the lock,
downloads only those files, rejects corrupt cache entries and verifies image decoding. `pin` explicitly
refreshes upstream selections; ordinary `fetch` does not change the lock. Raw files are cached in
`assets/trees/raw` (local only). Outputs, SHA256 provenance and a contact sheet are in `dist/tree-textures`.

Preparation embeds each twig's separate alpha into its diffuse image and inverts the green channel of
OpenGL normals to produce DirectX normals. It does not resample the originals or invent surface detail.
Roughness and normal maps must be treated as linear data when imported. Build mipmaps and choose texture
compression in the game asset pipeline after validating the target model. Do not resize an atlas independently
of its associated maps, rotate UV islands or apply it to an unrelated stock tree.

Before expanding: map the actual route inventory to assets; mark missing species, seasons and variants.
Next asset work is dedicated broadleaf atlases, optimised meshes with compatible UVs, LOD and road-level review.
The regional species-selection work in upstream [PR #1545](https://github.com/TecnaGamer/BeamNG.Earth/pull/1545)
is a separate dependency to review; no code from it is executed by this tool.
