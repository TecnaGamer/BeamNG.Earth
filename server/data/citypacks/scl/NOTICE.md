# City pack `scl`: Santiago de Chile's buildings (`server/data/citypacks/scl/`)

The tables `native/earthfast/src/citypack` reads for this pack when `BNE_CITY_PACKS` names `scl`. They are exported
from the Santiago pack's own files (its rules and archetypes, and its open-data pipeline). Open data
only: no cadastre, heritage register or other restricted source, and no photo pixels.

| File | What it is | Source | Licence |
|---|---|---|---|
| `pack.json` | the pack's id, name and materials, and its choices the kernel reads: trim and flat-roof looks, floor cap, top floors tier, and what a supermarket's format and chain make of its building (archetype, fascia board, own building or chain family, express band) | written from general knowledge of the city (see Authorship below) | MIT, with the code |
| `rules.json`, `archetypes.json`, `traits.json`, `income.json`, `atlas.json` | which archetype a footprint gets (zone, floors, area, class, use and facade material, with the words the rules use for the map's building classes and facade materials), the 21 archetypes (floors, roofs, palettes, facade bands) and the facade sheets' band layout | written from general knowledge of the city (see Authorship below) | MIT, with the code |
| `neighbourhoods.json` | neighbourhood outlines (a handful of points each) with their era and floors | drawn from general knowledge of the city (see Authorship below), placed on OSM `place=neighbourhood` points | ODbL 1.0, © OpenStreetMap contributors |
| `area.json` | the pack's area: the outline of the 15 comunas (Santiago, Recoleta, Quinta Normal, Lo Prado, Estación Central, Providencia, Ñuñoa, Las Condes, La Florida, La Reina, Macul, Peñalolén, Vitacura, Puente Alto, Pudahuel) | OSM administrative boundaries | ODbL 1.0, © OpenStreetMap contributors |
| `zones_open.json` | 250 m zone cells (residential, mixed, commercial ...) | derived from OSM land use, place names and heritage polygons and from Overture building footprints | ODbL 1.0, © OpenStreetMap contributors, Overture Maps Foundation |
| `heritage_osm.json` | OSM heritage polygons | OSM | ODbL 1.0, © OpenStreetMap contributors |
| `axis.json` | the Alameda / Providencia / Apoquindo axis (along Metro Line 1) and its reference points | OSM | ODbL 1.0, © OpenStreetMap contributors |
| `supermarkets.json` | supermarket points with their format | OSM `shop=supermarket`, Overture places (grocery / supermarket categories) | ODbL 1.0, © OpenStreetMap contributors; Overture places CDLA Permissive 2.0 |
| `parks.json` | park outlines and the share covered by building footprints | OSM / Overture land use, Overture footprints | ODbL 1.0, © OpenStreetMap contributors, Overture Maps Foundation |
| `open_heights.json.gz` | floors per footprint centre (delta-coded points) | Google Open Buildings 2.5D Temporal | CC BY 4.0, "Google Open Buildings" |

A zone's, neighbourhood's or rule's `district` is a comuna (Chile's municipality).

Authorship: `pack.json`, the rules, archetypes, traits, income table, atlas and neighbourhood outlines were written by
milkucha with AI coding agents (Claude Code), from general knowledge of the city. No third-party material went into
them beyond the open data listed above; street photos were looked at as references only. The facade textures this
pack's materials name are drawn by script (`urbiq/textures` in https://github.com/milkucha/BeamNG.Earth-Santiago, MIT), not by an image
generator, and hold no photo pixels.

The databases are under their own licences (ODbL 1.0, CC BY 4.0), separate from the MIT code.

The test fixtures of the kernel, `native/earthfast/src/citypack/fixtures/scl/` (`classify.json.gz`, `geom.json.gz`,
`mesh.json.gz`: 300 footprints of the area with what the Python engine the kernel was ported from made of them), are
derived from the same OpenStreetMap and Overture data (ODbL 1.0, © OpenStreetMap contributors, Overture Maps
Foundation), and their floors from Google Open Buildings 2.5D Temporal (CC BY 4.0, "Google Open Buildings").

SHA-256 of the files as committed (LF line endings; the cache key holds a hash of all of them,
`citypackbuildings.data_key()`, this NOTICE excepted):

```
c1815d57f55d608ebfaaa78610be23862a8c22b18863b634679427565d3fb529  archetypes.json
464154c5acaa494f33d4d5cb32fa102e42ca24f6cd57fabef030890d510f1643  area.json
8dfa8a2e973b9ee68f2502c91aed5e75b8caf2edb3c8267615592137515c4d0f  atlas.json
7200d59a06cb09eaf2a95e795e29a1589c5dccdada8f119cf46416e47352d798  axis.json
5620360d8122fd67aa1c1365350901eeef48b749a93e97f26af01f8e327b09f6  heritage_osm.json
353c77bfdf02924ee52b62278d19d83d899abc599891068d881db145109ae2c2  income.json
9e7d00f7aa00973315b2c67fdd348715242f746187b288c4463509fb99826cc0  neighbourhoods.json
c12b9c707588472febd233125b87fde0e5af2cffa3f7dfaa7552326a80bbab85  open_heights.json.gz
23a0efe0a7f119a165a358093a5c92821fae42610bc3c1d066749e23ddd5ed13  pack.json
a77ba5802a2daf0b428d627b01487cb1ee93bdd68199f03a57958082708d0dfa  parks.json
d086dae205ff56de8cb45b03e3fa42663e8b704320cb381707b51c416f5b36fe  rules.json
84a856e61242b0f36ad9bdc5eeab0c828a8ffd018ebdb35d13adada460665cce  supermarkets.json
45c6ece6a5c64f4674d9b2be63f4ddc022e7e8c44a69fec44a768b80aa787a4f  traits.json
92274ecb58fa90e11b1ea8d564e334be5f190b696f140b970622d46a5366aafe  zones_open.json
```
