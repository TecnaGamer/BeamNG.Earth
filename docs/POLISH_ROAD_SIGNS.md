# Polish road signs

Enable **Experimental → Road signs** in BeamNG. Polish sign designs and the bundled OpenStreetMap positions work without a token. The game checks each approach separately, so a mapped sign on one road leaves other approaches eligible for signs.

**Mapillary is off by default**, including for profiles with a token saved by an earlier version. Enter your client access token in **Mapillary access token** and choose **Save token**, or run `BeamNG.Earth.exe --configure-mapillary`. Both methods save the token locally with downloads off. To opt in for this profile, choose **Enable downloads** in the game and restart the world server. To remove the token, choose **Disable Mapillary** and restart the world server. OpenStreetMap signs remain available.

## Driving and coverage

The server checks sources in this order for each sign.

1. OpenStreetMap supplies 14,611 bundled sign nodes.
2. If you enabled Mapillary downloads for the active profile, recent observations from multiple images can fill gaps in OpenStreetMap.
3. The game estimates any remaining signs from road data.

The server skips any mapped sign it cannot match to a road or orient reliably. For example, a sign on the centreline of a two-way road needs a recorded direction because its position alone cannot tell which way it faces. The server uses only supported Polish designs, requires an exact match for limit values and checks the Geoportal PRG boundary again after moving a post to the shoulder.

### Which Mapillary observations qualify

The latest contributing observation (`last_seen_at`) must be within the past 24 months, and `images` must identify at least three distinct source images. The image count provides corroboration. The map feature API does not document a numerical confidence score for signs.

With Mapillary enabled, the server requests nearby Polish cells as road tiles load. It sends the token in the authorization header, saves observations by location and refreshes them by calendar month. Network latency can slow the first visit. If the service is offline or rate-limited, saved observations still have to pass the same checks, including the 24-month limit. The server ignores older cache records without the required evidence. The road cache key includes the observations used for the build. The sign layer uses the replacement signs that the road layer published.

### Which designs can appear

The catalogue contains **364 designs**. The game ships with 53 and the optional model preparer can install the other 311. This covers the designs in [the artwork manifest](../server/data/pl_signs/commons.json). It does not describe the number of signs photographed in Poland or guarantee complete road coverage.

The [class table](../server/data/pl_signs/mapillary-classes.json) maps 410 exact class names to 163 designs, including 50 of the bundled 53. Several pictogram variants can refer to the same Polish sign. The table uses the [Mapillary SDK class list](https://github.com/mapillary/mapillary-python-sdk/blob/ff47e3b5e12b54df8b01f26d2f4a047b34c376fa/tests/data/traffic_signs_filter_values.csv) and [sprite regions](https://github.com/mapillary/mapillary_sprite_source/blob/1465defa53e47e24b4cfb49e03288cc38652407b/mapping.json), plus two older aliases. It checks the full class name including the group. For example, a generic height restriction gives no clearance in metres. The server skips that class unless you have checked the actual sign.

For a sign you have verified, you can select **any of the 364 designs** in the active BeamNG user folder. Create `settings/beamngearth-mapillary-signs.json` as a UTF-8 JSON object up to 1 MiB. Replace the example ID with the numeric ID of the Mapillary map feature and copy its exact class name. Use the catalogue spelling after `PL:`.

```json
{
  "12345": {
    "object_value": "regulatory--height-limit--g1",
    "traffic_sign": "PL:B-16-3.5m"
  }
}
```

Keep the file private and restart the world server after editing it. The entry changes the design only when both the feature ID and class match. It cannot supply a position, enable downloads or bypass the age, image count, road, direction, installed model or OpenStreetMap checks. Removing the entry restores automatic matching. The road tile cache includes the resolved designs.

## Default signs

**World → Town signs** adds green E-17a entry and E-18a exit boards with the settlement name. Both sides share one two-post body. The exit face crosses out the name. The server reuses its settlement names, road network and land cover to estimate entrances. The location can differ from the physical sign. This layer works without a Mapillary token. It checks the Geoportal boundary at the roadside position and caches a 256 × 64 face for each distinct inscription and direction. D-42 and D-43 built-up area signs are separate road signs.

The Road signs switch controls both surveyed and generated signs. In Poland, supported generated designs use the same artwork as surveyed signs. At a Polish roundabout entrance, one model carries A-7 above C-12 on a shared steel post. The server matches both survey classes by approach and emits the assembly once, including across tile edges. A surveyed STOP takes precedence over inferred yield. A-8 remains an advance warning upstream. To suppress a generated duplicate, the surveyed sign must be on the same approach (up to 12 metres apart, within 2.5 metres laterally and 30 degrees of heading). A surveyed STOP or give-way takes precedence over a generated priority instruction, and a surveyed speed limit takes precedence over a generated limit on that approach. Other designs retain their existing placement. This changes sign graphics only. The driving graph, traffic lights and road markings are handled by their original generators.

## Models

Each of the 53 bundled models and 311 optional models uses one 256 × 256 DDS face with nine mip levels. The builder fits the visible SVG outline to the physical plate, excluding transparent margins. Changing the size of a sign keeps its texture coordinates, material and 64 mm post diameter. The game uses a retroreflectivity setting of 0.35. Credits, file pages and source hashes for bundled artwork are in `tools/sign_art/pl/sources.json`. With numpy, Pillow and resvg-py installed, run `python tools/build_pl_signs.py --mesh-only` to rebuild only the DAE geometry. Omit the flag to rebuild the DDS files and materials too.

Forest models have a full detail at 32 pixels and a lighter detail at 2 pixels. Both use the same material and face texture. The distant version simplifies the rim and posts, retaining separate arms on railway crossbucks. Collision stays the same at both distances. The server uses the first, full-detail mesh for generated replacement signs. Run the preparer again to update older optional models to revision 3. It reuses verified SVG originals when available.

With road signs disabled, the mod skips the optional catalogue and sign materials at startup. When enabled it checks the mesh and texture of an optional model on first use, including prewarming models seen on the previous drive.

### Plate sizes

The [Polish technical annex](https://eli.gov.pl/api/acts/DU/2019/2311/text/I/D20192311-c1.pdf#page=9) gives dimensions by group in section 1.2 and individual drawings in section 9. See also the [2021 drawings](https://eli.gov.pl/api/acts/DU/2021/2066/text.pdf#page=17), [2022 built-up area signs](https://dziennikustaw.gov.pl/D2022000237701.pdf#page=4) and [2026 supplemental signs](https://eli.gov.pl/api/acts/DU/2026/132/text.pdf#page=15).

| Design | Reference model | Procedural sizes |
|---|---|---|
| B-33 speed limit | 800 mm diameter | 600, 800, 900 or 1,000 mm |
| B-20 STOP | 800 mm across flats | 800 or 900 mm |
| A-7 give way | 900 mm nominal side | 900 or 1,050 mm |
| D-6 pedestrian crossing | 600 × 600 mm | 600 or 900 mm square |
| D-42 and D-43 built-up area | 1,200 × 700 mm | Surveyed only |

Generated signs reuse the road size class supplied by the existing placement kernels. For example, the speed sign generator distinguishes smaller urban roads, ordinary roads, expressways and motorways. This is an estimate based on available road data. A sign measured on the ground may differ. The OSM and optional Mapillary position records do not include physical dimensions. Those signs use the reference model for the design, as does the shared A-7/C-12 post. A rounded 900 mm warning triangle has a visible bounding box of about 821 × 725 mm.

`plate_mm` in `tools/build_pl_signs.py` lists the reference dimensions. For variable layouts the builder uses the aspect ratio of the artwork for the unspecified dimension. Supplementary panels use a representative parent sign. Some artwork depicts older designs. Its proportions can differ from current drawings. Mounts and poles are simplified.

Polish locality boards have separate 256 × 64 DDS faces on a shared 2.4 × 0.6 m body. The supports end underneath both faces. Entry shows the name, exit adds the red diagonal. Rebuild the Polish body with `python -c "from tools import generate_town_signs as t; t.write_body('pl', *t.PLATES['pl'])"` from the repository root.

### Preparing optional signs

Run the preparer again after upgrading from the earlier model pack. It rebuilds outdated plates from verified local originals when available. It keeps existing models if an update fails and lists any plates still using older dimensions.

Run `BeamNG.Earth.exe --prepare-pl-models` before starting the game to expand the library. It verifies each source against its Commons checksum and licence, generates its mesh and texture once, and records completed models in a separate unpacked mod. Restart the game and world server to pick them up. This downloads artwork only and leaves the Mapillary setting unchanged. The final count includes the bundled models. If it is below 364, check the list of missing designs and run the command again after any download limit expires. To reuse downloaded originals, pass `--originals DIRECTORY`. The current manifest includes licence information for all 364 designs so a local rebuild can run entirely offline. Each installed model needs both the DAE mesh and the DDS face.

## Updating positions

Run the importer on a source checkout. Install Shapely 2 or later. Reading a PBF also needs the Python package `osmium`. Input geometry uses WGS84 longitude and latitude. Download the [Geoportal national boundary as GeoJSON](https://ogcapi.geoportal.gov.pl/res/ims/maps/PRG/apiFeatures/collections/GranicaPanstwa/items?f=json&limit=1) to `poland-boundary.geojson`.

```sh
python tools/import_pl_signs.py --boundary poland-boundary.geojson --build-boundary --osm poland.osm.pbf
python tools/import_pl_signs.py --boundary poland-boundary.geojson --mapillary sample.geojson
```

Each command atomically replaces the named file. Include all exports you want to keep for that source. The other files keep their records. The server includes the OpenStreetMap data in its road tile cache keys. See the [source notice](../server/data/pl_signs/NOTICE.md) for the exact inputs and their terms.

The OSM importer accepts all 364 exact catalogue codes, with or without the `PL:` prefix. It also checks bracketed limits, for example `PL:B-16[3.5 m]` and `PL:B-33[50]`. It discards unsupported values, conflicting limits and incompatible units. An import can retain a sign even when the optional model is missing from the current installation. The server only places signs with installed models.

The `--mapillary` command produces an importer example. The four bundled records in `mapillary.json` lack observation dates and source image IDs, so the server never uses them to place signs. Keep the example to a small, attributed selection of derived observations from contributor exports (at most ten). Keep raw exports, Graph API responses and live cell caches out of release packages. [Mapillary terms of use](https://www.mapillary.com/terms)

For a private Graph API sample, choose an output directory outside the checkout. The importer requests up to ten features in one small bounding box. It prompts for the client access token or reads `MAPILLARY_ACCESS_TOKEN`.

```sh
python tools/import_pl_signs.py --boundary poland-boundary.geojson --bbox 17.488 53.724 17.506 53.733 --out ../local-sign-sample
```

To check the integration, run the following commands from the project root.

```sh
python -m unittest discover -s server/tests -p test_plsigns.py
python -m unittest discover -s server/tests -p test_plsignart.py
python -m unittest discover -s server/tests -p test_plmapillary.py
python -m unittest discover -s server/tests -p test_experimental.py
python tools/run_lua_tests.py test_settings test_trees
```
