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

## Default signs

**World → Town signs** adds green E-17a entry and E-18a exit boards with the settlement name. Both sides share one two-post body. The exit face crosses out the name. The server reuses its settlement names, road network and land cover to estimate entrances. The location can differ from the physical sign. This layer works without a Mapillary token. It checks the Geoportal boundary at the roadside position and caches a 256 × 64 face for each distinct inscription and direction. D-42 and D-43 built-up area signs are separate road signs.

The Road signs switch controls both surveyed and generated signs. In Poland, supported generated designs use the same artwork as surveyed signs. At a Polish roundabout entrance, one model carries A-7 above C-12 on a shared steel post. The server matches both survey classes by approach and emits the assembly once, including across tile edges. A surveyed STOP takes precedence over inferred yield. A-8 remains an advance warning upstream. To suppress a generated duplicate, the surveyed sign must be on the same approach (up to 12 metres apart, within 2.5 metres laterally and 30 degrees of heading). A surveyed STOP or give-way takes precedence over a generated priority instruction, and a surveyed speed limit takes precedence over a generated limit on that approach. Other designs retain their existing placement. This changes sign graphics only. The driving graph, traffic lights and road markings are handled by their original generators.

## Models

The executable includes 53 three-dimensional models, with a steel pole, metal rim, back and an individual 256 × 256 DDS texture with mipmaps. The original Wikimedia Commons SVG is scaled uniformly. Its visible outline determines the shape of the plate. The fronts of Polish signs, including locality boards, use the material's retroreflectivity at 0.35 for a mild headlight response. Credits, file pages and source hashes are in `tools/sign_art/pl/sources.json`. Rebuild these assets with `python tools/build_pl_signs.py` after installing numpy, Pillow and resvg-py. Rerunning model preparation refreshes the materials of previously prepared extras.

Run `BeamNG.Earth.exe --prepare-pl-models` before starting the game to expand the library. Its manifest lists 364 original designs including the bundled ones. It verifies each source against its Commons checksum and licence, generates its mesh and texture once, and records completed models in a separate unpacked mod. Restart the game and world server to pick them up. This downloads artwork only. It can resume after a download limit. To use originals already downloaded, pass `--originals DIRECTORY`. The mapping from Mapillary classes to exact Polish variants is in `server/data/pl_signs/mapillary-classes.json`.

## Updating positions

Run the importer on a source checkout. Install Shapely 2 or later. Reading a PBF also needs the Python package `osmium`. Input geometry uses WGS84 longitude and latitude. Download the [Geoportal national boundary as GeoJSON](https://ogcapi.geoportal.gov.pl/res/ims/maps/PRG/apiFeatures/collections/GranicaPanstwa/items?f=json&limit=1) to `poland-boundary.geojson`.

```sh
python tools/import_pl_signs.py --boundary poland-boundary.geojson --build-boundary --osm poland.osm.pbf
python tools/import_pl_signs.py --boundary poland-boundary.geojson --mapillary sample.geojson
```

Each command atomically replaces the named file. Include all exports you want to keep for that source. The other files keep their records. The server includes the OpenStreetMap data in its road tile cache keys. See the [source notice](../server/data/pl_signs/NOTICE.md) for the exact inputs and their terms.

The `--mapillary` command produces an importer example. The four bundled records in `mapillary.json` lack observation dates and source image IDs, so the server never uses them to place signs. Keep the example to a small, attributed selection of derived observations from contributor exports (at most ten). Keep raw exports, Graph API responses and live cell caches out of release packages. [Mapillary terms of use](https://www.mapillary.com/terms)

For a private Graph API sample, choose an output directory outside the checkout. The importer requests up to ten features in one small bounding box. It prompts for the client access token or reads `MAPILLARY_ACCESS_TOKEN`.

```sh
python tools/import_pl_signs.py --boundary poland-boundary.geojson --bbox 17.488 53.724 17.506 53.733 --out ../local-sign-sample
```

To check the integration, run the following commands from the project root.

```sh
python -m unittest discover -s server/tests -p test_plsigns.py
python -m unittest discover -s server/tests -p test_experimental.py
python tools/run_lua_tests.py test_settings test_trees
```
