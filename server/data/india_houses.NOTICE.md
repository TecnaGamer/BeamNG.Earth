# Indian house texture set

Contributor: the author of issue #1805. Files: `plaster`, `cement`, `brick`, `shutter`, `terrace`, `tiles`, `stone` and `wood` `.color.webp`
and `.normal.webp` under `mod/texture_sources/levels/beamng_earth/art/shapes/beamngEarth/in_houses/`.

Tool: OpenAI image generation through ChatGPT, prompted by the contributor on 2026-12-21 (two sets the same day). Model/version: **not
recorded**. Each prompt asked for a flat, evenly lit, object-free square texture; no reference images were given.

## Processing

1. Seamless: brick, shutter and wood were cropped to a whole number of their repeat (found by autocorrelation: 2 brick
   courses and 1 brick length; 1 shutter slat; 1 plank), the glazed tiles to their 2 x 2 checker (fixed 836 x 627 px,
   so the tiles end square), the rest to 86 %; then each edge was feather-blended into the
   opposite one over the overlap and the result resampled to 1024 x 1024 (Lanczos).
2. Hue: plaster, cement, shutter and terrace were scaled per channel to a neutral grey average (the procedural
   placeholder's), because the houses tint them by vertex colour. Brick, tiles, stone and wood keep the photo's colour.
3. Normal maps: derived from the colour map's luminance by `tools/build_india_houses.py`, at 512 x 512 (the luminance box-averaged down from 1024 x 1024 first; the colour maps stay 1024 x 1024).

## Licence and contributor confirmation

On 2026-12-21 the contributor confirmed that the set used only their own prompts and generated images, with no third-party
reference images, and dedicated their rights in it to CC0. To the extent possible under law, the contributor has
waived all copyright and related or neighboring rights in this generated texture set under
[CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/). This covers the source images and their
derived maps only.

## Prompts

Every prompt ended with the same sentence:

```text
Seamless tileable texture, perfectly flat orthographic front view, fills the whole frame edge to edge, even diffuse overcast light, no shadows, no perspective, no objects, no text, no watermark, photographic, realistic, square 1:1, 1024x1024 or larger.
```

- `plaster`: Weathered off-white painted cement plaster wall of a small-town house in Uttar Pradesh, India. Faint rain streaks, light grime, hairline cracks, subtle trowel marks. Nearly neutral colour, because it will be tinted in a game.
- `cement`: Unpainted grey cement-sand plaster wall of a house in India, slightly rough float finish, patchy damp marks, small cracks.
- `brick`: Exposed red clay brick wall of an Indian house, standard Indian bricks (230 x 75 mm faces) laid in English bond, thick uneven grey cement mortar joints, some mortar smears, slightly chipped edges. About 12 brick courses tall in the frame.
- `shutter`: Closed galvanised steel rolling shutter of an Indian shop, horizontal corrugated slats running across the full width of the frame, dull grey with light rust streaks and dust, slight dents.
- `terrace`: Flat concrete rooftop terrace of an Indian house seen from directly above, grey weathered concrete with darker black waterproofing patches, dust, small cracks.
- `tiles`: Glazed ceramic elevation wall tiles on the front of a house in a small Indian town, rectangular 300 x 450 mm tiles with a subtle mottled stone pattern in muted beige and maroon tones, thin grey grout lines, slight gloss, a little dust. About 3 tiles across and 4 tiles tall in the frame.
- `stone`: Natural stone wall cladding on the front of an Indian house, irregular split-face slate and sandstone strips in grey, rust and buff colours, laid in horizontal courses with tight joints, rough texture.
- `wood`: Wood-look exterior cladding panel on a modern Indian house facade, horizontal planks of warm brown teak-coloured high-pressure laminate, fine straight grain, narrow dark grooves between planks about 150 mm apart.
