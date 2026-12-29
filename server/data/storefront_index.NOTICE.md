# Storefront entrances and signs

`storefront_entrances.csv` (16,396 entrance points on 'brand' tagged buildings) and `storefront_totems.csv` (184 brand
signs on a post) are extracts of OpenStreetMap: **© OpenStreetMap contributors**, licensed under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Both files are themselves available under
that licence. They came in with doichoiboi's PR #1512, which fetched them through the public QLever OpenStreetMap
service (qlever.dev); the files were committed there on 13 December 2026, the date of the map data was not recorded.

`storefront_entrances.csv`: the way's id, the point, and whether the node is tagged as an entrance (1) or is where a
public footway ends at the building (0). `storefront_totems.csv`: the node's id and point, its brand, height in metres
and direction. The brand only picks a made-up storefront (`storefront_catalog.json`); no real name or logo is drawn.
