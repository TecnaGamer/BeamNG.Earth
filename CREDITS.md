# Credits

BeamNG.Earth is built on open data, open-source software and the work of many people. This file
lists every data source, service, library, tool and reference the project uses or has used, with
its licence and the attribution it asks for. In game, the data credits overlay (a small text in a
screen corner, on by default; docs/DEVTOOLS.md) names the sources of what is around the player right
now, and the settings page shows it together with the full attribution line of the session.

Status: **in use** = used by the current main branch; **branch** = on a feature branch, not merged
yet; **planned** = in the roadmap, not used yet; **reference** = consulted for research or tuning
only, nothing redistributed. Licence notes marked *(verify)* must be re-checked before any release.

## Interface translations

These are BeamNG.Earth translations contributed in PR #1484 and PR #1607, based on the mod's English text.
The locale codes match BeamNG.drive so language selection works with the game. The translation
work used AI assistance. The Polish in-game check covered the interface and key gameplay flows.

| Locale | Contributor | Translation source | Language review |
|---|---|---|---|
| `de-DE` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `es-ES` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `es-419` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `fr-FR` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `ja-JP` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `ko-KR` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `pl-PL` | ProGraMajster | AI-assisted translation from English | Manual in-game check by the contributor. Full catalog review pending |
| `pt-BR` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `pt-PT` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `ru-RU` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `zh-Hans` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `zh-Hant` | ProGraMajster | AI-assisted translation from English | Native-speaker review pending |
| `uk-UA` | Robitnik (PR #1607); messages added or reworded since: the project | AI-assisted translation from English | Native-speaker review pending |
| `cs-CZ` | Robitnik (PR #1607); messages added or reworded since: the project | AI-assisted translation from English | Native-speaker review pending |

## Regional furniture experiment (bundled, opt-in)

- `server/data/country_bounds.zip`: worldwide territorial countries/dependencies,
  Overture Maps Foundation divisions release 2026-09-23.1. **© OpenStreetMap
  contributors, Overture Maps Foundation.** Database under ODbL-1.0, separate
  from the MIT code. Scope and rebuild: `server/data/country_bounds.NOTICE.md`.
- `server/data/fr_town_signs.json.gz` and `fr_direction_signs.json.gz`: French
  OpenStreetMap sign/settlement snapshots, 29 October 2026, via Overpass.
  **© OpenStreetMap contributors.** ODbL-1.0; `server/data/fr_signs.NOTICE.md`.
- DejaVu Sans Bold and its generated shared sign alphabet: Bitstream Vera font
  licence, with DejaVu changes in the public domain. Full licence retained in
  `tools/fonts/DejaVu-LICENSE.txt` and the regional-sign asset directory.
  This is an approximate prototype typeface, not an official French road font.
- New concrete/wood/lantern/marker geometry and procedural grain/European sidewalk textures are
  original and follow the repository MIT licence. User-supplied street photographs
  were silhouette references only; no photo pixels or other authors' models are
  redistributed. The new kit uses country profiles, not named-village exceptions.

## Map data (downloaded at runtime by the companion server and cached on the player's disk)

| Data | Provider | Used for | Licence / terms | Attribution | Status |
|---|---|---|---|---|---|
| IGN BD TOPO, `troncon_de_route` (road links with per-vertex heights; Geoplateforme WFS, data.geopf.fr) | IGN (Institut national de l'information geographique et forestiere) | France: measured bridge deck and tunnel floor heights, and ground road heights where the terrain is coarse (`server/roadz.py`, BNE_ROADZ); the WFS request follows Madderose's PR #456 | Licence Ouverte / Etalab 2.0 | "IGN BD TOPO (Licence Ouverte 2.0)" | branch (2026-10-29) |
| IGN BD TOPO, `batiment` (buildings: eave height, roof rise, storeys, dwellings, wall and roof materials, use, nature; Geoplateforme WFS, data.geopf.fr), reduced on the player's computer to one record per building (a point inside its outline, its id and its outer outline) | IGN (Institut national de l'information geographique et forestiere) | France: measured building heights and roof rises, storeys, wall / roof materials and use joined to the map's footprints, and the buildings the map lacks (`server/bdtopo.py`, BNE_BDTOPO, BNE_BDTOPO_EXTRA; the latter from Madderose's PR #1422); the WFS request and the material codes follow Madderose's PR #456 | Licence Ouverte / Etalab 2.0 | "Buildings: IGN BD TOPO" (the overlay names it near cells with records; the full wording on the settings page: "IGN, BD TOPO (Licence Ouverte / Etalab 2.0), data changed") | dev |
| Provinces of Spain (`server/data/es_provinces.bin`, bundled, simplified) | Instituto Geográfico Nacional, as TopoJSON by [es-atlas](https://github.com/martgnz/es-atlas) 0.6.0 (Martín González, MIT) | Spain's architectural zones (`server/spainhouses.py`, BNE_ES_HOUSES, off by default); made by `tools/build_spain_regions.py` | CC BY 4.0 (the data), MIT (es-atlas; its text: `docs/licenses/es-atlas-LICENSE.txt`) | "© Instituto Geográfico Nacional" | branch (2026-12-29) |
| IGN BD TOPO, `haie` (mapped hedgerows and windbreaks: lines and heights; Geoplateforme WFS, data.geopf.fr) | IGN (Institut national de l'information geographique et forestiere) | France: trees and bushes along the mapped hedges (`server/hedgerows.py`, BNE_BDTOPO_HAIE; from Madderose's PR #1425) | Licence Ouverte / Etalab 2.0 | "Hedgerows in France: IGN, BD TOPO (Licence Ouverte / Etalab 2.0), data changed" | branch (2026-12-27) |
| Registre Parcellaire Graphique 2024, `parcelles_graphiques` (farmers' declared fields; only vineyards, olive groves and orchards are asked for; Geoplateforme WFS, data.geopf.fr) | IGN / Agence de services et de paiement (ASP) | France: vineyards, olive groves and orchards the map lacks (`server/cropland.py`, BNE_RPG; from Madderose's PR #1424) | Licence Ouverte / Etalab 2.0 | "Vineyards, olive groves and orchards in France: IGN / ASP, Registre Parcellaire Graphique 2024 (Licence Ouverte / Etalab 2.0), data changed" | branch (2026-12-27) |
| NVDB road network (API v4, nvdbapiles.atlas.vegvesen.no) | Statens vegvesen (Norwegian Public Roads Administration) | Norway: measured bridge, tunnel and road heights (`server/roadz.py`, BNE_ROADZ) | NLOD 2.0 | "Contains data under the Norwegian licence for Open Government data (NLOD) distributed by the Norwegian Public Roads Administration" | branch (2026-10-29) |
| NVDB Vegoppmerking type 99 (API v4) | Statens vegvesen | Opt-in measured centre and edge markings on supported roads in Norway (`BNE_NVDB_MARKINGS`) | [NLOD](https://www.nvdb.no/rammer-regelverk/vilkar-og-ansvar/vilkar-for-bruk-av-data/) | Inneholder data under norsk lisens for offentlige data (NLOD) tilgjengeliggjort av Statens vegvesen. | Fetched on demand. Bundled data and SHA-256 entries: none. |
| [NVDB Skiltplate type 96](https://dataut.vegvesen.no/dataset/nasjonal-vegdatabank) | Statens vegvesen | Surveyed Norwegian place-name and tunnel-name signs (`BNE_NVDB_SIGNS`). Fetched live, with zero bundled data files. | [NLOD 2.0](https://data.norge.no/nlod/no/2.0) | Inneholder data under norsk lisens for offentlige data (NLOD) tilgjengeliggjort av Statens vegvesen. | branch |
| NVDB paved widths (838, with 583 as fallback) and tunnel review inputs (67, 69, 581), API v4 (nvdbapiles.atlas.vegvesen.no) | Statens vegvesen | Opt-in road widths in Norway (`server/nvdb_widths.py`, `BNE_NVDB_WIDTHS`; from stormoliver4-svg's PR #1622) and the [tunnel data recipe](docs/nvdb-tunnel-data.md) | [NLOD](https://www.nvdb.no/rammer-regelverk/vilkar-og-ansvar/vilkar-for-bruk-av-data/) | Inneholder data under norsk lisens for offentlige data (NLOD) tilgjengeliggjort av Statens vegvesen. | Fetched through `netfetch`. No bundled files or SHA-256 entries. |
| swissTLM3D (2026-02 release, File Geodatabase on swisstopo's STAC data.geo.admin.ch, read by range requests), cut by `tools/build_swisstlm.py` into the "tlm" road-height cells (every road of a z14 cell, its heights and its kind of structure) | Federal Office of Topography swisstopo (Switzerland and Liechtenstein) | Switzerland and Liechtenstein: measured bridge, tunnel and road heights (`server/roadz.py`, BNE_ROADZ / BNE_ROADZ_TLM; cells from BNGE_ROADZ_TLM_URL or the cache) | opendata.swiss "Open use. Must provide the source. Use for commercial purposes allowed." (https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices) | "© swisstopo" | branch (2026-11-23) |
| Road Network (2nd generation) of the Transport Department (ArcGIS REST, portal.csdi.gov.hk, `td_rcd_1638949160594_2844` layer 10: centrelines, ELEVATION, ROUTE_NUM, STREET_ENAME) and the 2020 airborne LiDAR DTM and DSM of the Civil Engineering and Development Department (0.5 m sheets from bulkdata.csdi.gov.hk, sheet index `cedd_rcd_1629267205233_87895`) | Government of the Hong Kong SAR: Transport Department, Civil Engineering and Development Department (via DATA.GOV.HK and the CSDI Portal) | Hong Kong: measured bridge deck and road heights (`server/roadz.py` source "hk", `server/roadzhk.py`, BNE_ROADZ_HK); fetched by each player's companion and kept on their disk; plans made with them are never shared (no world bundle, BeamMP share or baked pack: `roadz.hk_cell`) | DATA.GOV.HK Terms of Use (https://data.gov.hk/en/terms-and-conditions) and CSDI Portal Terms and Conditions (https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en), read 2026-11-10: free use, distribution and reproduction for commercial and non-commercial purposes, with the source identified and the Government's intellectual property rights acknowledged; the user must indemnify the Government and the relevant organisations against claims arising from their use or distribution, and the terms may be revised without prior notice | "Road heights: Road and bridge heights in Hong Kong: Road Network of the Transport Department and 2020 LiDAR of the Civil Engineering and Development Department, (c) Government of the Hong Kong SAR, from DATA.GOV.HK and the CSDI Portal, data changed" (credits.py; the terms prescribe no wording, they ask for proper attribution to the Government, the relevant organisations, DATA.GOV.HK and the CSDI Portal) | branch (2026-11-10) |
| CEDD 2020 airborne LiDAR, 0.5 m DTM (the sheets of bulkdata.csdi.gov.hk the road heights read, sheet index `cedd_rcd_1629267205233_87895` layer 0, kept in <cache>/hklidar) | Government of the Hong Kong SAR: Civil Engineering and Development Department (via DATA.GOV.HK and the CSDI Portal) | Hong Kong: the near terrain (z15 and deeper) where its sheets are on disk, heights moved from HKPD to EGM2008 (`server/hkdtm.py`, BNE_HKDTM); fetched by each player's companion and kept on their disk; plans made on it are never shared (no world bundle, BeamMP share or baked pack: `roadz.hk_cell`) | DATA.GOV.HK Terms of Use and CSDI Portal Terms and Conditions, as the row above (read 2026-11-10) | "Elevation: 2020 LiDAR terrain model of the Civil Engineering and Development Department, (c) Government of the Hong Kong SAR, from DATA.GOV.HK and the CSDI Portal, data changed" (credits.py) | branch (2026-11-10) |
| Lamp Post Location Data of the Highways Department (ArcGIS REST, portal.csdi.gov.hk, `hyd_rcd_1629267205229_84645` layer 0 "Lamppost": LAMP_NO and the point), reduced on the player's computer to one record per lamp post (its number and place; nothing else kept) | Government of the Hong Kong SAR: Highways Department (via DATA.GOV.HK and the CSDI Portal) | Hong Kong: the places of street lamps, drawn as mapped street lamps (`server/hklamps.py`, BNE_HK_LAMPS); fetched by each player's companion and kept on their disk | DATA.GOV.HK Terms of Use (https://data.gov.hk/en/terms-and-conditions) and CSDI Portal Terms and Conditions (https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en), as the road heights' row above (read 2026-11-10; this dataset's own page was not read again for this row): free use, distribution and reproduction for commercial and non-commercial purposes, with the source identified and the Government's intellectual property rights acknowledged; the user must indemnify the Government and the relevant organisations against claims arising from their use or distribution, and the terms may be revised without prior notice | "Street lamps: HK Gov HyD (DATA.GOV.HK, CSDI)", in full "Street lamp positions in Hong Kong: Lamp Post Location Data of the Highways Department, (c) Government of the Hong Kong SAR, from DATA.GOV.HK and the CSDI Portal, data changed" (credits.py; the terms prescribe no wording, they ask for proper attribution to the Government, the relevant organisations, DATA.GOV.HK and the CSDI Portal) | branch (2026-11-19) |
| Building layer of the Lands Department (ArcGIS REST, portal.csdi.gov.hk, `landsd_rcd_1637211194312_35158` layer 0: BuildingBlockType, BaseHeight, TopHeight, Storeys), reduced on the player's computer to one record per building part (a point inside its outline, the outline's area, its height above the ground, storeys, tower or not; no geometry kept) | Government of the Hong Kong SAR: Lands Department (via the CSDI Portal) | Hong Kong: measured building heights and storeys joined to the map's footprints (`server/hkbuildings.py`, BNE_HK_BUILDINGS); the join follows France's `server/bdtopo.py`; fetched by each player's companion and kept on their disk | DATA.GOV.HK Terms of Use (https://data.gov.hk/en/terms-and-conditions) and CSDI Portal Terms and Conditions (https://portal.csdi.gov.hk/csdi-webpage/doc/TNC?lang=en), read 2026-11-10 (the terms of the road heights above; the dataset's own metadata, read 2026-11-18, adds only a note on its positional accuracy, 0.015-1.5 m): free use, distribution and reproduction for commercial and non-commercial purposes, with the source identified and the Government's intellectual property rights acknowledged; the user must indemnify the Government and the relevant organisations against claims arising from their use or distribution, and the terms may be revised without prior notice | "Buildings: Building heights and storeys in Hong Kong: Building layer of the Lands Department, (c) Government of the Hong Kong SAR, from the CSDI Portal, data changed" (credits.py; the terms prescribe no wording, they ask for proper attribution to the Government, the relevant organisations, DATA.GOV.HK and the CSDI Portal) | branch (2026-11-18) |
| USGS 3DEP lidar point clouds (Entwine Point Tiles, s3://usgs-lidar-public; footprints from Hobu's boundaries list, `server/usgs3dep_index.json.gz`, `tools/build_3dep_index.py`) | U.S. Geological Survey 3D Elevation Program (EPT builds by Hobu, Inc., AWS Open Data) | the US: bridge deck heights measured along each bridge (`server/roadz.py`, BNE_LIDAR_DECKS) | public domain (USGS) | "USGS 3DEP lidar" | branch (2026-10-29) |
| German road axes (ATKIS Basis-DLM, basemap.de Open Data GeoPackages of all 16 states), reduced by `tools/build_de_roads.py` to simplified lines with paved width, lanes, surface and class in the z10 shards `deroads/` of BeamNG.Earth-data | LGL, Bayerische Vermessungsverwaltung, Geoportal Berlin, LGB, Landesamt GeoInformation Bremen, LGV Hamburg, HVBG, LGLN, LAiV M-V, Geobasis NRW, LVermGeo RP, LVGL Saarland, GeoSN, LVermGeo ST, LVermGeo SH, TLBG | Germany: surveyed road widths, lanes and surfaces where the map has none (`server/germanroads.py`, BNE_DE_ROADS) | per state as for the LoD2 models below, plus Saarland: dl-de/by-2-0, "© GeoBasis DE/LVGL-SL, data changed"; Thuringia: dl-de/by-2-0, "© GDI-Th, data changed"; Hesse: free by law (HVGG), "HVBG Hessen, data changed" | as listed per state; the lines are changed data | active once the shards are published |
| German LoD2 building models (AdV CityGML, the states' open downloads), reduced by `tools/build_lod2_roofs.py` to one record per building (position, roofType, measuredHeight, roof height) in the z10 shards `lod2/` of BeamNG.Earth-data | LGL, Bayerische Vermessungsverwaltung, Geoportal Berlin, LGB, Landesamt GeoInformation Bremen, LGV Hamburg, HVBG, LGLN, LAiV M-V, Geobasis NRW, LVermGeo RP, GeoSN, LVermGeo ST, LVermGeo SH | Germany: each building's measured roof shape and height (`server/lod2roofs.py`, BNE_LOD2_ROOFS) | per state (sources: docs/LOD2_LICENCES.md): Baden-Württemberg: dl-de/by-2-0, "Datenquelle: LGL, www.lgl-bw.de, dl-de/by-2-0"; Bavaria: CC BY 4.0, "Bayerische Vermessungsverwaltung – www.geodaten.bayern.de, data changed"; Berlin: dl-de/zero-2.0, "none required"; Brandenburg: dl-de/by-2-0, "GeoBasis-DE / LGB, data changed"; Bremen: CC BY 4.0, "Landesamt GeoInformation Bremen, data changed"; Hamburg: dl-de/by-2-0, "Freie und Hansestadt Hamburg, LGV, data changed"; Hesse: dl-de/by-2-0, "HVBG Hessen, data changed"; Lower Saxony: CC BY 4.0, "© GeoBasis-DE/LGLN, data changed"; Mecklenburg-Vorpommern: CC BY 4.0, "© GeoBasis-DE/M-V, data changed"; North Rhine-Westphalia: dl-de/zero-2.0, "none required"; Rhineland-Palatinate: dl-de/by-2-0, "©GeoBasis-DE / LVermGeoRP, dl-de/by-2-0, www.lvermgeo.rlp.de [Daten bearbeitet]"; Saxony: dl-de/by-2-0, "Landesamt für Geobasisinformation Sachsen (GeoSN), data changed"; Saxony-Anhalt: dl-de/by-2-0, "© GeoBasis-DE / LVermGeo ST, data changed"; Schleswig-Holstein: CC BY 4.0, "© GeoBasis-DE/LVermGeo SH/CC BY 4.0, data changed" | as listed per state; the records are changed data | active once the shards are published |
| swissBUILDINGS3D 3.0 Beta (File Geodatabase per 1:25k sheet quarter, the newest year of each; swisstopo STAC data.geo.admin.ch), reduced by `tools/build_lod2_roofs.py` to one record per footprint (position, roof shape read from the roof faces by `tools/lod2_classify.py`, height from swisstopo's terrain point to the roof top, roof height) in the z10 shards `lod2-ch/` | Federal Office of Topography swisstopo (Switzerland and Liechtenstein) | Switzerland and Liechtenstein: each building's measured roof shape and height (`server/lod2roofs.py`, BNE_LOD2_ROOFS) | opendata.swiss "Open use. Must provide the source. Use for commercial purposes allowed." (terms_by; https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices: may be processed, used commercially and distributed, source reference mandatory) | "© swisstopo" | built locally, not published |
| Estonia's LoD2 building models (CityGML per municipality, geoportaal.maaruum.ee "Download 3D data"), reduced by `tools/build_lod2_roofs.py` to one record per building (position, roof shape read from the faces by `tools/lod2_classify.py`, measuredHeight, roof height; foundations and ruins left out) in the z10 shards `lod2-ee/` | Maa- ja Ruumiamet (Republic of Estonia Land and Spatial Development Board) | Estonia: each building's measured roof shape and height (`server/lod2roofs.py`, BNE_LOD2_ROOFS) | Land and Spatial Development Board open data licence 01.01.2025 (https://geoportaal.maaruum.ee/opendata-licence): free, commercial use, derivatives and redistribution allowed; the licensor, the title and the date of the data must be named, and the licence (or its link) passed on with redistributed data | "Building 3D model data: Republic of Estonia Land and Spatial Development Board 2026" | built locally, not published |
| LINZ 1 m lidar surface and terrain models of 106 surveys (Cloud-Optimised GeoTIFFs with LERC, `s3://nz-elevation`, https://nz-elevation.s3-ap-southeast-2.amazonaws.com/), LINZ's NZ Building Outlines (ArcGIS feature service, 3.2 million outlines drawn from its aerial photos) and its aerial photos (`s3://nz-imagery`), reduced by the contributor's build tool (not in this repository yet) to one record per building (position, roof shape and pitch read from the surface minus the terrain under the outline, height, roof height, roof colour from the photo) in the z10 shards `lod2-nz/` | Toitū Te Whenua Land Information New Zealand and the councils that commissioned the surveys (the licensor named in each survey's STAC collection) | New Zealand: each building's measured roof shape, height and roof colour (`server/lod2roofs.py`, BNE_LOD2_ROOFS) | CC BY 4.0 | "Roof shapes, heights and colours in New Zealand: LiDAR 1m DSM and DEM, aerial photos and NZ Building Outlines, Toitū Te Whenua Land Information New Zealand and the councils that commissioned the surveys (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/), measured from the surface models, data changed" | built locally 2026-12-22 (national, 2,446,571 buildings), not published |
| Vienna's generalised roof model (Generalisiertes Dachmodell LOD2.1, CityGML per 1:1000 sheet, wien.gv.at/ma41datenviewer/downloads/geodaten/lod2_gml/; the sheets from the OGD WFS layer ogdwien:MZKBLATT1000OGD), reduced by `tools/build_lod2_roofs.py` to one record per building part (position, roofType by name, measuredHeight, roof height) in the z10 shards `lod2-wien/` | Stadt Wien, MA 41 Stadtvermessung | Vienna: each building's measured roof shape and height (`server/lod2roofs.py`, BNE_LOD2_ROOFS) | CC BY 4.0 (Open Government Wien; wien.gv.at/stadtentwicklung/stadtvermessung/geodaten/dachmodell/daten-lod2.html, digitales.wien.gv.at/ogd-nutzungsbedingungen) | "Datenquelle: Stadt Wien – data.wien.gv.at" | built locally, not published |
| Natural Earth v5.1.2: 1:50m country and state / province boundary lines, 1:110m country label points, 1:10m populated places (scalerank <= 8) | Natural Earth (naturalearthdata.com; GeoJSON from github.com/nvkelso/natural-earth-vector) | the world map's Layers: borders and place names (shipped with the mod, `ui/.../maplayers.js`, ~0.7 MB) | public domain | "Made with Natural Earth" (not required) | in use |
| Natural Earth v5.1.2: 1:10m roads (the US Interstates and US routes, with their numbers) | Natural Earth (naturalearthdata.com; GeoJSON from github.com/nvkelso/natural-earth-vector) | the world map's Layers > Highways: the lines and route shields while zoomed out (shipped with the mod, `ui/.../maphighways.js`, ~1.2 MB, loaded only while the layer is on; built by `tools/build_map_highways.py`) | public domain | "Made with Natural Earth" (not required) | in use |
| MD iMAP Six-Inch Imagery 2023-2025 (0.15 m), MapServer export | State of Maryland, MD iMAP / Department of Information Technology (DoIT) | the near ground imagery in Maryland (`--imagery` source "md6in", first in the chain there) | free distribution with acknowledgement (service metadata; re-verify before release) | "State of Maryland, MD iMAP / DoIT" | in use |
| National Bridge Inventory 2025 (all states, delimited; item 43B main span design, item 48 span) | U.S. Department of Transportation, Federal Highway Administration (FHWA) | which bridges are trusses (and arches, suspension, cable-stayed, movable) in the US: the 15,060 notable records, shipped with the server (`server/bridges_us.npz`, ~180 kB, built by `tools/build_bridge_db.py`; `server/bridgetypes.py`) | public domain (US federal) | "Bridge types: FHWA National Bridge Inventory" (not required) | branch (2026-10-18) |
| Wikidata: bridges with a structural type (instance of suspension / cable-stayed / arch / tied-arch / truss / cantilever / bascule / vertical-lift / swing / girder / beam bridge, or a subclass), their coordinates, longest span (P2787) and length (P2043) | Wikidata contributors (wikidata.org) | which bridges are arches, suspension, cable-stayed, trusses or movable worldwide, and their spans (7,956 bridges shipped with the server, `server/bridges_wd.npz`, ~75 kB, built by `tools/build_bridge_wikidata.py` with the Wikidata Query Service; `server/bridgetypes.py`) | CC0 1.0 | "Bridge types: Wikidata" (not required) | branch (2026-10-18) |
| German states' LoD2 building models (BeamNG.Earth-data Pages `lod2/`, built by `tools/build_lod2_roofs.py`, PR #872) | LGL Baden-Württemberg, Bayerische Vermessungsverwaltung, Geoportal Berlin, LGB Brandenburg, Landesamt GeoInformation Bremen, LGV Hamburg, HVBG Hessen, LGLN Niedersachsen, LAiV Mecklenburg-Vorpommern, Geobasis NRW, LVermGeo Rheinland-Pfalz, GeoSN Sachsen, LVermGeo Sachsen-Anhalt | one record per building part (position, roof type, measured height, roof height; no geometry), downloaded per ~25 km tile when the player first drives in Germany and cached on their disk (`server/lod2roofs.py`; BNE_LOD2_ROOFS=off) | changed data under dl-de/by-2-0, dl-de/zero-2.0 and CC BY 4.0 (each state's attribution in the data site's lod2/ATTRIBUTION.md) | "Roofs: German states' LoD2 roofs (GeoBasis-DE)" (the overlay names it near a shard; the full wording on the settings page) | dev |
| swissBUILDINGS3D 3.0 Beta (BeamNG.Earth-data Pages `lod2-ch/`, built by `tools/build_lod2_roofs.py`) | Federal Office of Topography swisstopo | one record per footprint (position, roof type read from the faces, height, roof height; no geometry), downloaded per ~25 km tile when the player first drives in Switzerland or Liechtenstein and cached on their disk (`server/lod2roofs.py`; BNE_LOD2_ROOFS=off) | changed data, swisstopo's open terms (source required) | "Roofs: swisstopo (swissBUILDINGS3D)" (the overlay names it near a shard; the full wording "© swisstopo" on the settings page) | not published |
| Estonia's LoD2 building models (BeamNG.Earth-data Pages `lod2-ee/`, built by `tools/build_lod2_roofs.py`) | Republic of Estonia Land and Spatial Development Board | one record per building (position, roof type read from the faces, measured height, roof height; no geometry), downloaded per ~25 km tile when the player first drives in Estonia and cached on their disk (`server/lod2roofs.py`; BNE_LOD2_ROOFS=off) | changed data under the Board's open data licence (its link goes in the data site's lod2-ee/ATTRIBUTION.md) | "Roofs: Estonian Land and Spatial Development Board" (the overlay names it near a shard; the full wording "Building 3D model data: Republic of Estonia Land and Spatial Development Board 2026" on the settings page) | not published |
| New Zealand's measured roofs (BeamNG.Earth-data Pages `lod2-nz/`; not asked for until published) | Land Information New Zealand and the councils that commissioned the lidar surveys | one record per building (position, roof type, height, roof height, roof colour; no geometry), downloaded per ~25 km tile when the player first drives in New Zealand and cached on their disk (`server/lod2roofs.py`; BNE_LOD2_ROOFS=off) | changed data, CC BY 4.0 | "Roofs: LINZ and councils (lidar, aerial photos, building outlines)" (the overlay names it near a shard; the full wording on the settings page) | not published |
| Vienna's generalised roof model (BeamNG.Earth-data Pages `lod2-wien/`, built by `tools/build_lod2_roofs.py`) | Stadt Wien | one record per building part (position, roof type, height, roof height; no geometry), downloaded per ~25 km tile when the player first drives in Vienna and cached on their disk (`server/lod2roofs.py`; BNE_LOD2_ROOFS=off) | changed data under CC BY 4.0 | "Roofs: Stadt Wien (data.wien.gv.at)" (the overlay names it near a shard; the full wording "Datenquelle: Stadt Wien – data.wien.gv.at" on the settings page) | not published |
| The German states' surface and terrain models (DOM / DGM, 1 m; Bavaria's DOM 0.2 m, Hamburg's, Brandenburg's and Schleswig-Holstein's image-based): WCS of North Rhine-Westphalia (www.wcs.nrw.de), Brandenburg with Berlin (isk.geobasis-bb.de), Mecklenburg-Vorpommern (geodaten-mv.de), Hesse (inspire-hessen.de) and Saxony-Anhalt (geodatenportal.sachsen-anhalt.de); open tiles of Bavaria (geodaten.bayern.de), Baden-Wuerttemberg (opengeodata.lgl-bw.de), Lower Saxony (LGLN opengeodata), Rhineland-Palatinate (geobasis-rlp.de), Saxony (GeoSN geocloud), Thuringia (geoportal-th.de), Hamburg (daten-hamburg.de), Bremen (geo.bremen.de) and Schleswig-Holstein (geodaten.schleswig-holstein.de), found through mundialis' open tile indices; sampled once along every road bridge by `tools/build_de_decks.py`; BeamNG.Earth-data Pages `dedecks/` | Geobasis NRW, GeoBasis-DE/LGB, Geoportal Berlin, GeoBasis-DE/M-V, HVBG, LVermGeo ST, Bayerische Vermessungsverwaltung, LGL-BW, LGLN, LVermGeoRP, GeoSN, GDI-Th, LGV Hamburg, GeoInformation Bremen, LVermGeo SH | each bridge deck's measured height over the road or water under it (`server/dedom.py`, roadz.py's lidar path; BNE_DE_DECKS=off); the game reads only the shards, never the services (GitHub #1079). Saarland publishes no open surface model | dl-de/zero-2.0 (NRW, Hesse), dl-de/by-2.0 (Brandenburg, Berlin, Saxony-Anhalt, Baden-Wuerttemberg, Lower Saxony, Rhineland-Palatinate, Saxony, Thuringia, Hamburg), CC BY 4.0 (Bavaria, Bremen, Schleswig-Holstein), no conditions (Mecklenburg-Vorpommern) | each state's line in `dedecks/ATTRIBUTION.md` and the manifest's `credit` | active once the shards are published |
| 3D Model Repository (3dmr.eu; its API: /api/search, /api/info, /api/model) | 3D Model Repository contributors (3dmr.eu, run by FOSSGIS e.V.; github.com/fossgis/3dmr) | 3D models of landmarks and buildings linked to OpenStreetMap objects by their `3dmr=<id>` tag, placed where they stand: downloaded when the player first drives near one and cached on their disk, never shipped with the mod (`server/threedmr.py`; the settings page's "3D models from 3dmr.eu" turns them off) | each model its own: CC0 1.0 (licence 0 of the API) or CC BY 4.0 with attribution given to "3D Model Repository" and no further attribution (licence 1) | "3D models: 3D Model Repository (3dmr.eu)" (the overlay names it near a model) | branch (3dmr-models) |
| NOAA NCEI DEM Global Mosaic (bathymetry; CUDEM ~3 m along the US coasts, coarser elsewhere), ImageServer export | NOAA National Centers for Environmental Information (NCEI) | sea floor depths (`--sea on`, `server/seacarve.py`) | US federal government data, public domain *(verify)* | "NOAA NCEI" | in use |
| USDA NAIP orthoimagery (0.3-0.6 m, 2024-25 flights), through USDA FPAC's NAIP ImageServer (exportImage) | U.S. Department of Agriculture (FPAC / FSA) | the near ground imagery in the lower 48 states where this service has it (`--imagery` source "naipusda", tried before "naip") | public domain (US federal) | "USDA NAIP" | in use |
| USDA NAIP orthoimagery (0.3-0.6 m), through the USGS NAIP ImageServer (exportImage) | U.S. Department of Agriculture (FSA) / U.S. Geological Survey | the near ground imagery in the lower 48 states (the block's photo, the nearest far tiles; `--imagery` source "naip") | public domain (US federal) | "USDA NAIP via USGS The National Map" | in use |
| USGS National Map ImageryOnly (NAIP-based orthoimagery) | U.S. Geological Survey | ground imagery in the US | public domain (US federal) | "Imagery: USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program" (USGS's requested credit line) | in use |
| ESA WorldCover Sentinel-2 RGBNIR composite 2021 (`s3://esa-worldcover-s2`), tone-mapped into the project's own tile packs (`tools/build_s2_packs.py`, `tiles.tgforever.net/s2wc/v1/`, imagery sources "bngs2" and "bngs2fine") | European Space Agency / WorldCover consortium (VITO); contains modified Copernicus Sentinel data 2021 | ground imagery worldwide where no aerial photo is: the far rings at the packs' own zooms (z0-13) and, enlarged, the nearer ground outside the US and the regional services; the 3D map's globe (its land); the colour reference of `--colormatch s2` (enlarged to z14) | CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/; the files' own metadata: "CC-BY 4.0") | "Contains modified Copernicus Sentinel data 2021 (ESA WorldCover Sentinel-2 composite, CC BY 4.0)" (imagery.py, credits.py) | in use |
| Sentinel-2 cloudless 2023 | EOX IT Services GmbH (s2maps.eu), contains modified Copernicus Sentinel data 2023 | was: ground imagery worldwide, the `--colormatch s2` reference and the 3D map's globe, until 2026-11-23 | CC BY-NC-SA 4.0 (non-commercial, share-alike; every EOX year after 2017 is) | "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2023)" | **removed** 2026-11-23: never fetched; the caches made from it are made again (colormatch v2, globe v2, map tiles format 3, the chain in every texture key) |
| EOX Maps Terrain Light and Overlay (bright) tiles (`terrain-light_3857`, `overlay_bright_3857`, native to z14) | EOX IT Services GmbH (maps.eox.at); data © OpenStreetMap contributors, Natural Earth and others | the world map's Layers: the "Map" base map and the "Roads & labels" overlay (server/maptiles.py, fetched only for the tiles the map shows, cached) | EOX: "Just feel free to use them. We just ask for a link back", provided as is; data ODbL and others | "Map: Terrain Light [and Overlay] by EOX IT Services GmbH (maps.eox.at), data © OpenStreetMap contributors and others" (the map's credit line while either layer is shown) | in use (2026-10-16) |
| Sentinel-2 cloudless 2016 | EOX IT Services GmbH, contains modified Copernicus Sentinel data 2016 (& 2017) | the global imagery fallback: open sea, the ice past the packs, everything when the CDN switch has the packs off; the 3D map's globe at sea; the world map's low zooms at sea; the `--colormatch` reference where the packs have nothing; the level preview image | CC BY 4.0 | "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016 & 2017)" (EOX's June 2026 wording; imagery.py uses it) | in use |
| Mapterhorn terrain tiles | Mapterhorn (aggregating many national and global elevation sources) | elevation (zooms 0-12 also repacked from its planet.pmtiles onto the project's tile host, `tools/build_mt_packs.py`: storing and redistributing the tiles with attribution is allowed, the maintainer in mapterhorn/mapterhorn#317) | per source, see https://mapterhorn.com/attribution | "Elevation: Mapterhorn (https://mapterhorn.com/attribution)" | in use |
| Copernicus DEM GLO-30 (Cloud-Optimised GeoTIFFs on AWS Open Data, `s3://copernicus-dem-30m`; their overviews round the poles) | ESA / European Union, DLR e.V. and Airbus Defence and Space (Copernicus programme) | elevation of the polar caps from 85 deg on, where Mapterhorn and every Web-Mercator source stop (Antarctica's ice sheet to the South Pole; `server/polardem.py`) | Copernicus DEM licence (GLO-30 public: free use and redistribution with the attribution) | "Produced using Copernicus WorldDEM-30 (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved" (credits.py) | branch (2026-10-22) |
| AWS Terrain Tiles (Terrarium) | Mapzen / Linux Foundation, hosted on AWS Open Data; sources incl. SRTM, GMTED2010, ETOPO1, USGS 3DEP/NED, and others | elevation fallback | per source, see https://github.com/tilezen/joerd/blob/master/docs/attribution.md | "AWS Terrain Tiles / Mapzen" + source list | in use |
| LidarBC bare-earth DEMs (1 m GeoTIFFs, https://nrs.objectstore.gov.bc.ca/gdwuts, product `dem`; index of Vancouver Island's NTS sheets in `server/lidarbc_index.json.gz`, `tools/build_lidarbc_index.py`) | Province of British Columbia (LidarBC, https://lidar.gov.bc.ca) | near terrain from z14 down in BC where flown, newest flight first (`server/lidarbc.py`) | Open Government Licence - British Columbia | "Contains information licensed under the Open Government Licence - British Columbia (LidarBC)" (credits.py) | branch (2026-10-23) |
| LidarBC surface models (1 m DSM GeoTIFFs, same bucket, product `dsm`; index `server/lidarbc_dsm_index.json.gz`) | Province of British Columbia (LidarBC) | measured canopy height (DSM - DEM) for the trees in BC where flown, instead of Meta / WRI's estimate (`server/maprasters.py` bc_canopy) | Open Government Licence - British Columbia | "Canopy height: contains information licensed under the Open Government Licence - British Columbia (LidarBC); Meta and World Resources Institute (WRI)" (mapdata.LIDAR_CANOPY); overlay: "Canopy height: LidarBC (OGL-BC), Meta & WRI" | branch (2026-10-23) |
| LidarBC orthophotos (10-15 cm GeoTIFFs, same bucket, product `orthophoto`; the streamable ones: JPEG or with overviews; index `server/lidarbc_ortho_index.json.gz`) | Province of British Columbia (LidarBC) | the near ground imagery where flown (`--imagery` source "bcortho", `server/bcortho.py`) | not confirmed: the Open Government Licence - British Columbia covers LidarBC's lidar; no record found puts these orthophotos under it, so none is claimed *(verify)* | "LidarBC orthophotos, (c) Province of British Columbia, data changed" | branch (2026-10-23) |
| LINZ aerial photos (Cloud-Optimised GeoTIFFs of 274 colour urban and rural flights, 4 cm to 50 cm, in the open bucket `nz-imagery` on AWS, https://nz-imagery.s3-ap-southeast-2.amazonaws.com/; index of each flight's tiles `server/nzortho_index.json.gz`, `tools/build_nzortho_index.py`) | Land Information New Zealand (LINZ) and the councils that commissioned the flights (each flight's licensors: "New Zealand aerial photos: licensors" below) | the near ground imagery in New Zealand with the Ground setting on aerial photos (BNE_NZORTHO=0: off), newest fine flight first (`--imagery` source "nzortho", `server/nzortho.py`) | CC BY 4.0 | "Aerial photos (c) Land Information New Zealand (LINZ) and the councils that commissioned them, CC BY 4.0, data changed" | in use (2026-12-28) |
| HRDEM mosaic, 1 m DTM (Cloud-Optimised GeoTIFFs, https://canelevation-dem.s3.ca-central-1.amazonaws.com/hrdem-mosaic-1m/) | Natural Resources Canada (CanElevation series) | terrain from z13 down in Canada where LidarBC has none (`server/hrdem.py`) | Open Government Licence - Canada | "Contains information licensed under the Open Government Licence - Canada (Natural Resources Canada, HRDEM - CanElevation Series)" (credits.py) | branch (2026-10-23) |
| Open-Meteo forecast API | Open-Meteo.com (weather models from national weather services) | real weather, time zone | CC BY 4.0 data, free non-commercial API use | "Weather data by Open-Meteo.com" | in use |
| Photos of places for add-ons (`server/placephotos.py`, `api.placePhotos`; commons.wikimedia.org, upload.wikimedia.org) | the photographers, via Wikimedia Commons | a photo of a place an add-on shows, made smaller; only when the player turned the setting on | each file's own free licence (CC BY, CC BY-SA, CC0, public domain), passed on with its link | per photo: author, licence and link, shown by the add-on | off by default |
| Photos of places for add-ons (`server/placephotos.py`; graph.mapillary.com and its image hosts) | the photographers, via Mapillary | the same, from the street, only with the player's own Mapillary token | CC BY-SA 4.0; Mapillary's terms of use (https://www.mapillary.com/terms, read 2026-12-27: attribution with its logo and a link back) | per photo: author, "Mapillary", licence and link, shown by the add-on | off by default |
| NOAA IMS Daily Northern Hemisphere Snow and Ice Analysis (G02156) | U.S. National Ice Center / NOAA, distributed by NSIDC (`noaadata.apps.nsidc.org`) | where snow lies (Experimental "Local snow", one file a day) | NOAA product. Licence not named, citation required as a condition of use, no rate limit listed, no availability guarantee, and NSIDC downloads are not for operational use. The NSIDC Data Policies page has yet to be reviewed. [G02156 dataset page](https://nsidc.org/data/g02156/versions/1) (read 2026-11-30). | "U.S. National Ice Center. 2008. IMS Daily Northern Hemisphere Snow and Ice Analysis (G02156, Version 1). NSIDC. DOI 10.7265/N52R3PMC. Subset: daily 1 km snow cover." | in use (Experimental) |
| EGM2008 / EGM96 geopotential model | U.S. National Geospatial-Intelligence Agency (via GeographicLib data files) | real gravity incl. regional anomalies | public domain (NGA) *(verify the mirror's terms)* | "Gravity model: EGM2008, NGA" | in use |
| OpenStreetMap | OpenStreetMap contributors | roads, buildings, water, signs, places | ODbL 1.0 | "© OpenStreetMap contributors" | planned |
| Overture Maps GeoParquet, release 2026-11-18.0 (transportation, buildings, base: water, land use, infrastructure; places; divisions), via its STAC index | Overture Maps Foundation (from OpenStreetMap, TomTom, Microsoft, Google, Esri Community Maps, USGS 3DEP and others) | the map-data pipeline (`server/mapdata.py`): roads, buildings, water, land use, infrastructure, gas stations (places, `server/gasstations.py`); street widths measured between building footprints (`server/roadwidth.py`); the status bar's town, state and country names (divisions: localities' points and the regions' and countries' names, `server/placenames.py`) | per theme (https://docs.overturemaps.org/attribution/, read 2026-12-28): transportation "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Data from TomTom."; buildings "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Esri Community Maps contributors. Available under CC BY 4.0. Global ML Building Footprints. Licensed by Microsoft under the Open Database License. Google Open Buildings. Available under CC BY 4.0. USGS 3D Elevation Program Digital Elevation Program. Qian Shi, et al. A First High-quality Vector Data of Buildings in East Asian Countries Based on a Comprehensive Large-scale Mapping Framework. Zenodo, 22 July 2023, doi:10.5281/zenodo.8174931. Available under CC BY 4.0. Work derived from BTN 2024 ign.es. Available under CC BY 4.0. Contains information licensed under the Open Government Licence – Vancouver from the City of Vancouver, BC, Canada."; base "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Data from the Daylight Map Distribution. ESA WorldCover. © ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium. Available under CC BY 4.0 DEED. Data products from ETOPO1. Available under Open Data Commons Public Domain Dedication and License. Data from GLOBathy. Available under CC0 1.0 (assumed)."; places "Data from Meta. Available under CDLA Permissive 2.0. Data from Microsoft. Available under CDLA Permissive 2.0. Data from PinMeTo. Available under CDLA Permissive 2.0. Data from Krick. Available under CDLA Permissive 2.0. Data from RenderSEO. Available under CDLA Permissive 2.0. Data from DAC. Available under CDLA Permissive 2.0. Data from BrightQuery. Available under CDLA Permissive 2.0. Data from Birdeye. Available under CDLA Permissive 2.0. Data from Uberall. Available under CDLA Permissive 2.0. Data from OpenTravel Alliance. Available under CDLA Permissive 2.0. Data from Foursquare. Copyright 2024 Foursquare Labs, Inc. All rights reserved. Available under Apache 2.0. Foursquare data was transformed to the Overture schema. Changed: 2026-03-18. NOTICE.txt. Data from AllThePlaces. Available under CC0 1.0." (`overture.THEME_LICENCES`, whole). Each cell's provenance lists the source datasets and licences of its features; the CC BY ones (Esri Community Maps, Google Open Buildings, the East Asia buildings, BTN) need their credit in the overlay where they are shown (`CellData.provenance` names them). The local cache is a derivative database kept on the player's disk, not redistributed; the project's published compact cells and tile packs (`docs/HOSTING.md`) do pass such data on, and so does a map data pack (`tools/worldlab/pack.py`), if one is published, with the licences, credits and licence texts in it | "© OpenStreetMap contributors, Overture Maps Foundation" (Overture's own wording) | branch (feature/mapdata) |
| OpenStreetMap borders of the Belgian regions | OpenStreetMap contributors | `server/belgium.py`: the borders between Flanders, Wallonia and Brussels, simplified to about 200 m (relations [53134](https://www.openstreetmap.org/relation/53134), [90348](https://www.openstreetmap.org/relation/90348), [54094](https://www.openstreetmap.org/relation/54094); 23 December 2026), for the speed limits by law | [ODbL 1.0](https://www.openstreetmap.org/copyright) | "© OpenStreetMap contributors" | in use |
| OpenStreetMap Happy Jack turbine snapshot | OpenStreetMap contributors | Phase 1: [node 1175681635](https://www.openstreetmap.org/node/1175681635), a single verified wind generator; source and retrieval metadata in `server/wind_turbine_phase1.json` | [ODbL 1.0](https://www.openstreetmap.org/copyright) | "© OpenStreetMap contributors" | Phase 1 (2026-11-01) |
| Worldwide OpenStreetMap wind turbine index, from [GMWID](https://gmwid.geomermaids.com/) | OpenStreetMap contributors; OSM/Geofabrik distribution by GMWID / Geomermaids | Bundled `server/wind_turbines.npz`: 473,629 mapped active individual generators; only original OSM tags and geometry, excluding registry/enrichment rows. Release, hashes, filters and attribution in `server/wind_turbines.provenance.json`; rebuild with `tools/build_windturbines.py` | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/), [source attribution](https://parquetry.geomermaids.com/gmwid/ATTRIBUTION.txt) | "© OpenStreetMap contributors" | global turbines (2026-11-01) |
| OpenStreetMap shop entrances and signs on posts, through [QLever](https://qlever.dev/) | OpenStreetMap contributors | Bundled `server/data/storefront_entrances.csv` and `server/data/storefront_totems.csv`, for the experimental Storefronts; `server/data/storefront_index.NOTICE.md` | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | "© OpenStreetMap contributors" | storefronts, off by default |
| Overture Maps GeoParquet, release 2026-11-18.0 (transportation, buildings, base: water, land use, infrastructure; places; divisions), via its STAC index | Overture Maps Foundation (from OpenStreetMap, TomTom, Microsoft, Google, Esri Community Maps, USGS 3DEP and others) | the map-data pipeline (`server/mapdata.py`): roads, buildings, water, land use, infrastructure, gas stations (places, `server/gasstations.py`); street widths measured between building footprints (`server/roadwidth.py`); the status bar's town, state and country names (divisions: localities' points and the regions' and countries' names, `server/placenames.py`), the communes of the town entry signs (divisions, `server/townsigns.py`) | per theme (https://docs.overturemaps.org/attribution/, read 2026-12-28): transportation "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Data from TomTom."; buildings "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Esri Community Maps contributors. Available under CC BY 4.0. Global ML Building Footprints. Licensed by Microsoft under the Open Database License. Google Open Buildings. Available under CC BY 4.0. USGS 3D Elevation Program Digital Elevation Program. Qian Shi, et al. A First High-quality Vector Data of Buildings in East Asian Countries Based on a Comprehensive Large-scale Mapping Framework. Zenodo, 22 July 2023, doi:10.5281/zenodo.8174931. Available under CC BY 4.0. Work derived from BTN 2024 ign.es. Available under CC BY 4.0. Contains information licensed under the Open Government Licence – Vancouver from the City of Vancouver, BC, Canada."; base "ODbL. © OpenStreetMap contributors. Available under the Open Database License. Data from the Daylight Map Distribution. ESA WorldCover. © ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium. Available under CC BY 4.0 DEED. Data products from ETOPO1. Available under Open Data Commons Public Domain Dedication and License. Data from GLOBathy. Available under CC0 1.0 (assumed)."; places "Data from Meta. Available under CDLA Permissive 2.0. Data from Microsoft. Available under CDLA Permissive 2.0. Data from PinMeTo. Available under CDLA Permissive 2.0. Data from Krick. Available under CDLA Permissive 2.0. Data from RenderSEO. Available under CDLA Permissive 2.0. Data from DAC. Available under CDLA Permissive 2.0. Data from BrightQuery. Available under CDLA Permissive 2.0. Data from Birdeye. Available under CDLA Permissive 2.0. Data from Uberall. Available under CDLA Permissive 2.0. Data from OpenTravel Alliance. Available under CDLA Permissive 2.0. Data from Foursquare. Copyright 2024 Foursquare Labs, Inc. All rights reserved. Available under Apache 2.0. Foursquare data was transformed to the Overture schema. Changed: 2026-03-18. NOTICE.txt. Data from AllThePlaces. Available under CC0 1.0."; divisions "ODbL. © OpenStreetMap contributors. Available under the Open Database License. geoBoundaries. Available under CC BY 4.0. Esri Community Maps contributors. Available under CC BY 4.0. Land Information New Zealand (LINZ). Available under CC BY 4.0. © Microsoft - Maps Entity Variant Names. Available under the Open Database License." (`overture.THEME_LICENCES`, whole). Each cell's provenance lists the source datasets and licences of its features; the CC BY ones (Esri Community Maps, Google Open Buildings, the East Asia buildings, BTN) need their credit in the overlay where they are shown (`CellData.provenance` names them). The local cache is a derivative database kept on the player's disk, not redistributed; the project's published compact cells and tile packs (`docs/HOSTING.md`) do pass such data on, and so does a map data pack (`tools/worldlab/pack.py`), if one is published, with the licences, credits and licence texts in it | "© OpenStreetMap contributors, Overture Maps Foundation" (Overture's own wording) | branch (feature/mapdata) |
| ESA WorldCover 10 m 2021 v200 (`esa-worldcover` S3 COGs) | European Space Agency / WorldCover consortium (VITO) | land cover per cell (`server/mapdata.py`); planned: surface types, ground materials | CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/; the files' own metadata: "CC-BY 4.0") | "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium" (the files' copyright line) | branch (feature/mapdata) |
| Meta / WRI High Resolution Canopy Height Maps v2 (CHMv2, 1.19 m, `dataforgood-fb-data` S3 COGs) | Meta and World Resources Institute | canopy height per cell (`server/mapdata.py`); planned: tree placement | CC BY 4.0 (https://registry.opendata.aws/dataforgood-fb-forests/) | "Canopy height: Meta & WRI" in the overlay; full: "Canopy height: Meta and World Resources Institute (WRI), High Resolution Canopy Height Maps" (the registry's citation: "Meta and World Resources Institude (WRI) - 2024. High Resolution Canopy Height Maps (CHM). Source imagery for CHM © 2016 Maxar.", sic, written for v1) | branch (feature/mapdata) |
| [SR16 Skogressurskart WMS](https://data.norge.no/nb/data-services/98e9498a-97a5-3ed4-9466-4d4f2cfbe053/sr16-skogressurskart-16x16-meter-wms), `SRVTRESLAG` | Norsk institutt for bioøkonomi (NIBIO) | Dominant stand types select canopy tree models in mainland Norway with `BNE_SR16=on`. WMS rasters are cached locally. No SR16 files are bundled. | [Norwegian Licence for Open Government Data 1.0](https://publications.europa.eu/resource/authority/licence/NLOD_1_0) | Contains data from NIBIO, SR16 Skogressurskart, under NLOD 1.0. The project uses the stand classes to select tree models. | branch |
| Beck et al. (2023) High-resolution (1 km) Köppen-Geiger maps for 1901–2099, the 1991–2020 map at 0.1° (`koppen_geiger_tif.zip` from figshare record 21789074, file 1991_2020/koppen_geiger_0p1.tif, kept as `server/koppen_1991_2020_0p1.png`, values unchanged) | Hylke E. Beck, Tim R. McVicar, Noemi Vergopolan, Alexis Berg, Nicholas J. Lutsko, Ambroise Dufour, Zhenzhong Zeng, Xin Jiang, Albert I. J. M. van Dijk, Diego G. Miralles | the climate class at a point (`server/climate.py`): the forest ambience's sound set (`server/vegetation.py`) | CC BY 4.0 (the figshare record's licence, read 2026-10-26) | "Climate: Beck et al. (Koppen-Geiger)" in the overlay; full: "Beck, H. E., et al. High-resolution (1 km) Köppen-Geiger maps for 1901–2099 based on constrained CMIP6 projections. Scientific Data 10, 724 (2023)" | dev |
| RESOLVE Ecoregions 2017 (`Ecoregions2017.zip` from https://storage.googleapis.com/teow2016/, linked from https://ecoregions.appspot.com; rasterized at 0.05° by `tools/build_ecoregions.py` as `server/ecoregions_2017_0p05.png` with names and biomes in `server/ecoregions_2017.json`) | RESOLVE; Eric Dinerstein, David Olson, Anup Joshi and coauthors | the ecoregion at a point (`server/ecoregion.py`); the regional trees' zones and the species rules (`server/vegetation.py`) | CC BY 4.0 (the site's licence and each record's LICENSE field, read 2026-11-17) | "Ecoregions: RESOLVE (Dinerstein et al. 2017)" in the overlay; full: "Dinerstein, E., et al. An Ecoregion-Based Approach to Protecting Half the Terrestrial Realm. BioScience 67(6), 534-545 (2017)" | dev (PR #1545, ambafatima) |
| Copernicus Global Land Service Land Cover 100 m, collection 3, epoch 2019, Forest Type layer (Zenodo record 3939050, `PROBAV_LC100_global_v3.0.1_2019-nrt_Forest-Type-layer_EPSG-4326.tif`; the conifers' and evergreen broadleaves' shares of the forest per 0.05° counted by `tools/build_leaftype.py` into `server/leaftype_2019.png`) | Contains modified Copernicus Service information 2020; Marcel Buchhorn, Bruno Smets, Luc Bertels and coauthors (VITO) | the forest type used to limit conifers in deciduous woods (`server/leaftype.py`) | CC BY 4.0 (the Zenodo record's licence, read 2026-11-17) | "Forest type: Copernicus Land Cover 100 m" in the overlay; full: "Contains modified Copernicus Service information 2020 (Copernicus Global Land Service Land Cover 100 m, collection 3, epoch 2019, Forest Type layer; Buchhorn et al., doi:10.5281/zenodo.3939050)"; cite: "Buchhorn, M., et al. Copernicus Global Land Service: Land Cover 100m: collection 3: epoch 2019: Globe (Version V3.0.1). Zenodo, doi:10.5281/zenodo.3939050" | used (PR #1545, ambafatima) |
| ForestPaths European Tree Genus Map 2020, early access (Zenodo 10.5281/zenodo.13341104; 10 m classes Larix, Picea, Pinus, Fagus, Quercus, other needleleaf, other broadleaf, no trees, in EPSG:3035 COG tiles; sampled at its 40 m overview and counted per genus per 0.05° by `tools/build_treegenus.py` into `server/treegenus_2020.npz`) | De Keersmaecker, W., Zanaga, D., Senf, C., Viana-Soto, A., Klapper, J., Blickensdörfer, L., Govaere, L., Lerink, B., Leyman, A., Schelhaas, M.-J., Teeuwen, S., Verkerk, P. J., Van De Kerchove, R. (VITO, TUM and partners; ForestPaths) | Europe's tree genera at a point (`server/treegenus.py`, half of Europe's conifer share in `server/leaftype.py`); Europe's conifer share and tree species (`server/vegetation.py`) | CC BY 4.0 (the Zenodo record's licence, read 2026-11-18) | "Tree genera: ForestPaths European Tree Genus Map" in the overlay; full: "De Keersmaecker, W., et al. (2025). European Tree Genus Map 2020 (Early Access Release). Zenodo. https://doi.org/10.5281/zenodo.13341104" | dev (PR #1545, ambafatima) |
| ESA Land Cover CCI Global Land Cover Maps v2.0.7, the 2015 map (300 m, from CEDA's open archive), condensed by the data repo's `tools/build_leaftype_pack.py` to the evergreen share of the trees and the tree cover at 0.05° (the Product User Guide v2.0's plant functional types per class), on the project's tile host (`leaftype/<version>/`) | ESA Land Cover CCI project team; Defourny, P. (UCLouvain) | the winter looks' evergreen share (`server/winterpacks.py`: W2 white ground, W4 bare trees) | Land Cover CCI terms and conditions: "may be used by any user for any purpose", acknowledging the ESA Climate Change Initiative and the Land Cover CCI project and citing the dataset (read 2026-11-24) | "ESA Land Cover CCI project team; Defourny, P. (2019): ESA Land Cover Climate Change Initiative (Land_Cover_cci): Global Land Cover Maps, Version 2.0.7. Centre for Environmental Data Analysis" | branch (2026-11-24) |
| ESA Land Cover CCI Global Land Cover Maps v2.0.7, the 2015 map (300 m, CEDA's global GeoTIFF `ESACCI-LC-L4-LCCS-Map-300m-P1Y-2015-v2.0.7.tif`), for a second leaf type map: the conifers' and evergreen broadleaves' shares of the tree pixels per 0.05° counted by `tools/build_leaftype_cci.py` into `server/leaftype_cci_2015.png` | ESA Land Cover CCI project team; Defourny, P. (UCLouvain) | builder only: the map is not built or shipped yet; once it is, it should be averaged with LC100's for the conifers' share (`server/leaftype.py` PATHS) | Land Cover CCI terms and conditions (CEDA): "may be used by any user for any purpose", acknowledging the ESA Climate Change Initiative and the Land Cover CCI project and citing the dataset (read 2026-12-14; the record lists no DOI, its catalogue URL https://catalogue.ceda.ac.uk/uuid/b382ebe6679d44b8b0e68ea4ef4b701c is the identifier) | "ESA Land Cover CCI project team; Defourny, P. (2019): ESA Land Cover Climate Change Initiative (Land_Cover_cci): Global Land Cover Maps, Version 2.0.7. Centre for Environmental Data Analysis, https://catalogue.ceda.ac.uk/uuid/b382ebe6679d44b8b0e68ea4ef4b701c" | dev (builder only) |
| JRC Global Surface Water v1.5 (1984-2024), occurrence (30 m, the provider's open listing), condensed by the data repo's `tools/build_water_pack.py` to the share of water at 0.004° in 2° shards, on the project's tile host (`watershare/<version>/`) | European Commission Joint Research Centre / Google (Pekel, Cottam, Gorelick, Belward) | the far views' water share for the winter looks (`server/winterpacks.py`) | produced under the Copernicus Programme, "provided free of charge, without restriction of use"; products credit the dataset and the article (read 2026-11-24) | "Source: EC JRC/Google"; full: "Pekel, J.-F., Cottam, A., Gorelick, N., Belward, A. S. High-resolution mapping of global surface water and its long-term changes. Nature 540, 418-422 (2016)" | branch (2026-11-24) |
| OpenStreetMap oil wells (man_made=petroleum_well / pumping_rig), one Overpass API export (2026-10-26, in 30° longitude bands) kept as `server/oil_wells.npz` (positions to 1e-6°, flags: gas, pump=no; closed wells left out) by `tools/build_oilwells.py` | OpenStreetMap contributors | the pump jacks at oil wells (`server/oilwells.py`, the mod's `pumpjacks.lua`) | ODbL 1.0 (https://opendatacommons.org/licenses/odbl/): `oil_wells.npz` is a derived database of OpenStreetMap and is itself available under the ODbL | "© OpenStreetMap contributors" (the overlay's Map line names OpenStreetMap wherever its data is shown) | dev |
| OpenStreetMap refineries and petrochemical plants (industrial=refinery / petrochemical areas), one Overpass API export (2026-10-26) kept as `server/refineries.npz` (rings to 1e-6°) by `tools/build_refineries.py` | OpenStreetMap contributors | the refinery sounds (`server/industry.py`, the mod's `ambience.lua`) | ODbL 1.0: `refineries.npz` is a derived database of OpenStreetMap and is itself available under the ODbL | "© OpenStreetMap contributors" | dev |
| Thermal power plants and their mapped cooling towers and chimneys, merged by `tools/build_powerplants.py` into `server/power_plants.npz` (provenance, inputs and hashes: `server/power_plants.provenance.json`): OpenStreetMap's power=plant through [GMWID](https://gmwid.geomermaids.com/) (with the EIA-860M plants it adds in the US), OSM's man_made=chimney / cooling_tower from one Overpass API export (2026-11-27), WRI's Global Power Plant Database v1.3.0, Global Energy Monitor's Global Coal Plant Tracker (GreenInfo Network's copy, Aug 2023), GeoNuclearData (from IAEA PRIS, Mar 2024), powerplantmatching (PyPSA) and the hand-checked list `tools/data/power_plants_manual.json` | OpenStreetMap contributors; World Resources Institute, Global Energy Observatory, Google, KTH, Enipedia; Global Energy Monitor; Cristian Stoica (GeoNuclearData); PyPSA; U.S. EIA | the Power plants feature: the map layer, the plants' steam plumes, lights and generic buildings, the mapped cooling towers and chimneys (`server/powerplants.py`, the mod's `plantstream.lua` / `plumes.lua`) | ODbL 1.0: `power_plants.npz` is a derived database of OpenStreetMap and GeoNuclearData and is itself available under the ODbL; GPPD, GEM and powerplantmatching data CC BY 4.0 | "© OpenStreetMap contributors; Global Power Plant Database (WRI et al.); Global Energy Monitor; GeoNuclearData; powerplantmatching" | dev |
| Earth Power Plants add-on v2.1.0 (its plant rules and status list, generic plant layout, plume maths, generated kit models and textures) | devo343 | the Power plants feature (`tools/build_powerplants.py`, earthfast `powerplants.rs`, `tools/build_powerplant_kit.py`, `tools/build_plume_assets.py`, the mod's `plumes.lua`, `plantstream.lua`) | used and built in with the author's permission (2026-11-27) | "Power plants based on devo343's Earth Power Plants" | dev |
| Gemeindeverzeichnis GV100AD (Gebietsstand 30.09.2026), its Gemeinden (Satzart 60: name, Kreis, Textkennzeichen Stadt / Markt / Gemeinde) kept as `server/data/de_gemeinden.json.gz` by `tools/build_de_gemeinden.py` | Statistisches Bundesamt (Destatis), for the statistical offices of the Bund and the Länder | German town signs: "Stadt", "Markt" or "Gemeinde" before an Ortsteil's Gemeinde on its small line, and which of a village's places is its Gemeinde (`server/townentry.py` de_kind, de_town) | reproduction and distribution, also in extracts, permitted with the source given (the file's own notice) | "© Statistisches Bundesamt (Destatis), 2026" | in use |
| OurAirports (airports.csv, runways.csv; the nightly dump at https://davidmegginson.github.io/ourairports-data/, read 2026-10-11) | OurAirports (David Megginson and contributors) | airports and runways: positions, lengths, widths, surfaces, elevations, headings, displaced thresholds, helipads (`server/airports.py`; graded runways and markings) | Public domain. The terms of use at https://ourairports.com/data/, verbatim: "All data is released to the Public Domain, and comes with no guarantee of accuracy or fitness for use." (read 2026-10-11 from the Internet Archive capture of 2026-09-29: ourairports.com's TLS certificate had expired that day). The download repository github.com/davidmegginson/ourairports-data is under The Unlicense. Credit is welcome, not required | "Airports: OurAirports (public domain)" (`airports.CREDIT`) | branch (feature/airports) |
| NLCD | U.S. Geological Survey / MRLC | US land cover detail | public domain | "NLCD, USGS/MRLC" | planned |
| GEBCO grid | GEBCO Compilation Group | ocean and lake depths | public domain with attribution | "GEBCO Compilation Group (year) GEBCO Grid" | planned |
| NOAA coastal DEMs / Great Lakes bathymetry | NOAA NCEI | coastal and lake depths | public domain | "NOAA NCEI" | planned |
| Connecticut orthophotos (tile cache, cteco.uconn.edu) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "ct2023", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "CT ECO 2023 orthoimagery (CC0)" | in use |
| Massachusetts orthophotos (tile cache, tiles.arcgis.com) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "ma2025", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "MassGIS 2025 aerial imagery" | in use |
| District of Columbia orthophotos (WMS / ArcGIS export, imagery.dcgis.dc.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "dc2025", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "DC OCTO 2025 orthophoto (CC BY 4.0), data changed" | in use |
| Indiana orthophotos (tile cache, di-ingov.img.arcgis.com) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "indiana", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Indiana IGIO orthoimagery (CC0)" | in use |
| Ohio orthophotos (tile cache, maps.ohio.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "ohio", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "OGRIP OSIP orthoimagery (public domain)" | in use |
| North Carolina orthophotos (tile cache, services.nconemap.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "ncarolina", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "NC OneMap orthoimagery (NC CGIA, NC 911 Board)" | in use |
| Pennsylvania orthophotos (tile cache, imagery.pasda.psu.edu) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "penn", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "PEMA orthoimagery via PASDA" | in use |
| Virginia orthophotos (tile cache, vginmaps.vdem.virginia.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "virginia", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "VGIN VBMP imagery" | in use |
| New York State orthophotos (WMS / ArcGIS export, orthos.its.ny.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "newyork", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "NYS ITS GIS Program Office orthoimagery" | in use |
| New Jersey orthophotos (tile cache, maps.nj.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "newjersey", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "NJ OIT Office of GIS 2020 orthoimagery" | in use |
| Delaware orthophotos (tile cache, imagery.firstmap.delaware.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "delaware", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Delaware FirstMap 2024 imagery" | in use |
| Vermont orthophotos (tile cache, maps.vcgi.vermont.gov) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "vermont", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "VCGI orthoimagery" | in use |
| Switzerland orthophotos (tile cache, wmts.geo.admin.ch) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "swiss", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "(c) swisstopo SWISSIMAGE" | in use |
| France orthophotos (tile cache, data.geopf.fr) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "france", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "IGN BD ORTHO (Licence Ouverte 2.0)" | in use |
| Portugal aerial orthophotos 2018 / 2021 (cartografia.dgterritorio.gov.pt WMS) | Direcao-Geral do Territorio (DGT) | Mainland ground and map imagery, 2021 northern coverage before 2018 (`--imagery` source "pt_dgt2021", then source "pt_dgt2018") | CC BY 4.0; [DGT catalogue and conditions](https://www.dgterritorio.gov.pt/novo-catalogo-de-ortofotos-de-portugal-continental-no-centro-de-dados-da-dgt); see docs/PORTUGAL_IMAGERY.md | "DGT Portugal orthophotos 2021 (CC BY 4.0), data changed"; "DGT Portugal orthophotos 2018 (CC BY 4.0), data changed" | contribution |
| Spain orthophotos (tile cache, tms-pnoa-ma.idee.es) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "spain", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Obra derivada de PNOA maxima actualidad 2026 CC-BY 4.0 scne.es ((c) IGN Espana), data changed" (IGN's form for derived works) | in use |
| Netherlands orthophotos (tile cache, service.pdok.nl) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "netherlands", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Beeldmateriaal.nl / PDOK (CC BY 4.0, not verified for this layer), data changed" (the Actueel_orthoHR licence field not read yet) | in use |
| Luxembourg orthophotos (tile cache, wmts1.geoportail.lu) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "luxembourg", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "geoportail.lu orthophoto (CC0)" | in use |
| Austria orthophotos (tile cache, maps.wien.gv.at) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "austria", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Datenquelle: basemap.at (CC BY 4.0), data changed" | in use |
| South Tyrol (Italy) orthophoto 2024 (WMS, geoservices.buergernetz.bz.it, layer gvcc-Orthoimagery:Aerial-2024-RGB) | Consorzio dei Comuni della Provincia di Bolzano / Südtiroler Gemeindenverband (the record's owner, not the Province) | the near and middle-distance ground imagery in South Tyrol (`--imagery` source "it_bolzano", ahead of the national 2012 orthophoto) | CC BY 4.0 (its GeoNetwork record, Aerial-2024-RGB; read 2026-12-14) | "Orthophoto 2024 (c) Consorzio dei Comuni della Provincia di Bolzano / Suedtiroler Gemeindenverband (CC BY 4.0), data changed" | in use |
| Italy national orthophoto 2012 (WMS, wms.pcn.minambiente.it, layers OI.ORTOIMMAGINI.2012.32 and .33) | Geoportale Nazionale, Ministero dell'Ambiente e della Sicurezza Energetica (MASE); imagery acquired by AGEA | the near and middle-distance ground imagery in Italy outside South Tyrol (`--imagery` source "it_pcn") | not confirmed: the service's capabilities state AccessConstraints "Nessuno" and Fees "Nessuna condizione applicata" and name no licence; the CC BY 4.0 noted in our research was another layer (2008) *(verify)* | "Geoportale Nazionale (MASE) orthophoto 2012, imagery by AGEA (the service states: AccessConstraints Nessuno), data changed" | in use |
| Czechia orthophotos (tile cache, ags.cuzk.gov.cz) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "czechia", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Ortofoto (c) CUZK, 2026 (CC BY 4.0), data changed (re-encoded for the map; reprojected and processed for terrain)" (CUZK's terms: the year and a description of the changes) | in use |
| Estonia orthophotos (tile cache, tiles.maaamet.ee) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "estonia", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Ortofoto: Republic of Estonia Land and Spatial Development Board (Maa- ja Ruumiamet) 2026 (open data licence, https://geoportaal.maaruum.ee/opendata-licence), data changed" (the 2025 open data licence: licensor, title and date) | in use |
| Flanders (Belgium) orthophotos (WMS / ArcGIS export, geo.api.vlaanderen.be) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "flanders", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Digitaal Vlaanderen orthophoto" | in use |
| Belgium platform heights (open data "perronhoogten-in-stations", opendata.infrabel.be) | Infrabel | two numbers worked out from it in `server/railstations.py` (the usual platform height at larger and smaller stations); the list itself is not shipped or downloaded | CC0 1.0 | none required | in use |
| Bavaria (Germany) orthophotos (WMS / ArcGIS export, geoservices.bayern.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_bayern", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Bayerische Vermessungsverwaltung - www.geodaten.bayern.de, DOP20 (CC BY 4.0), data changed" | in use |
| Poland orthophoto (WMS, mapy.geoportal.gov.pl, PZGIK ORTO HighResolution) | Główny Urząd Geodezji i Kartografii (GUGiK) | the near and middle-distance ground imagery in Poland (`--imagery` source "poland") | free to download and use for any purpose (geoportal.gov.pl orthophoto page; no access or use conditions in its INSPIRE record, read 2026-10-22) | "Ortofotomapa (c) GUGiK, geoportal.gov.pl" | in use |
| North Rhine-Westphalia (Germany) orthophotos (WMS / ArcGIS export, www.wms.nrw.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_nrw", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Geobasis NRW DOP (dl-de/zero-2-0)" | in use |
| Baden-Wuerttemberg (Germany) orthophotos (WMS / ArcGIS export, owsproxy.lgl-bw.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_bw", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Datenquelle: LGL-BW (2026) dl-de/by-2-0, www.lgl-bw.de, DOP20, data changed" | in use |
| Lower Saxony (Germany) orthophotos (WMS / ArcGIS export, opendata.lgln.niedersachsen.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_nds", ahead of NAIP / USGS / Sentinel-2) | CC BY 4.0 (the service's capabilities, 2026-12-14; not dl-de/by-2-0 as listed before) | "(c) GeoBasis-DE/LGLN (2026) CC BY 4.0, Niedersachsen DOP20, data changed" | in use |
| Berlin (Germany) orthophotos (WMS / ArcGIS export, gdi.berlin.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_berlin", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Geoportal Berlin TrueDOP 2024 (dl-de/zero-2-0)" | in use |
| Hesse (Germany) orthophotos (WMS / ArcGIS export, www.gds-srv.hessen.de) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "de_hessen", ahead of NAIP / USGS / Sentinel-2) | free by the Hesse geodata law (HVGG; the service's capabilities, 2026-12-14): automated access and changes allowed, the source credited with the changes marked (section 18) | "HVBG Hessen DOP20 (free use under the Hesse geodata law, HVGG), data changed" | in use |
| Japan orthophotos (tile cache, cyberjapandata.gsi.go.jp) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "japan", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Made by processing GSI Japan (Geospatial Information Authority of Japan) seamless photo tiles; GRUS satellite imagery (c) Axelspace" (GSI's terms: processed use says so; GRUS tiles credit Axelspace) | in use |
| Hamburg (Germany) orthophotos 2024 (WMS, geodienste.hamburg.de, DOP time series pinned to TIME=2024: its satellite years are under a closed licence) | Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung (LGV) | the near and middle-distance ground imagery there (`--imagery` source "de_hamburg", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0 (the 2024 LGV flight only); re-verify before release | "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung (LGV), DOP 2024 (dl-de/by-2-0), data changed" | contribution |
| Bremen (Germany) orthophotos 2023 (WMS, geodienste.bremen.de) | Landesamt GeoInformation Bremen | the near and middle-distance ground imagery there (`--imagery` source "de_bremen", ahead of NAIP / USGS / Sentinel-2) | CC BY 4.0 ("Quellenvermerk: Landesamt GeoInformation Bremen"); re-verify before release | "Landesamt GeoInformation Bremen DOP20 2023 (CC BY 4.0), data changed" | contribution |
| Schleswig-Holstein (Germany) orthophotos (WMS, dienste.gdi-sh.de) | LVermGeo SH | the near and middle-distance ground imagery there (`--imagery` source "de_sh", ahead of NAIP / USGS / Sentinel-2) | CC BY 4.0; re-verify before release | "(c) GeoBasis-DE/LVermGeo SH/CC BY 4.0, data changed" | contribution |
| Mecklenburg-Vorpommern (Germany) orthophotos (WMS, www.geodaten-mv.de; the copyright the service burns into each image's top-left corner is cut off: imagery_regional.MARGIN) | LAiV M-V | the near and middle-distance ground imagery there (`--imagery` source "de_mv", ahead of NAIP / USGS / Sentinel-2) | CC BY 4.0 (LAiV, Kurzbeschreibung WMS DOP); re-verify before release | "(c) GeoBasis-DE/M-V 2025 (CC BY 4.0), data changed" | contribution |
| Brandenburg (Germany) orthophotos (WMS, isk.geobasis-bb.de) | LGB Brandenburg | the near and middle-distance ground imagery there (`--imagery` source "de_bb", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0; re-verify before release | "(c) GeoBasis-DE/LGB, dl-de/by-2-0, data changed" | contribution |
| Saxony-Anhalt (Germany) orthophotos (WMS, www.geodatenportal.sachsen-anhalt.de) | LVermGeo ST | the near and middle-distance ground imagery there (`--imagery` source "de_st", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0 (LVermGeo open data); re-verify before release | "(c) GeoBasis-DE / LVermGeo ST, dl-de/by-2-0, data changed" | contribution |
| Saxony (Germany) orthophotos (WMS, geodienste.sachsen.de) | GeoSN | the near and middle-distance ground imagery there (`--imagery` source "de_sn", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0 (GeoSN open data); re-verify before release | "Quelle: GeoSN, dl-de/by-2-0, data changed" | contribution |
| Thuringia (Germany) orthophotos (WMS, www.geoproxy.geoportal-th.de) | TLBG / GDI-Th | the near and middle-distance ground imagery there (`--imagery` source "de_th", ahead of NAIP / USGS / Sentinel-2) | CC BY 4.0; re-verify before release | "(c) GDI-Th (CC BY 4.0), data changed" | contribution |
| Saarland (Germany) orthophotos 2026 (WMS, geoportal.saarland.de) | LVGL Saarland | the near and middle-distance ground imagery there (`--imagery` source "de_saarland", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0; re-verify before release | "(c) GeoBasis DE/LVGL-SL (2026), dl-de/by-2-0, data changed" | contribution |
| Rhineland-Palatinate (Germany) orthophotos (WMS, geo4.service24.rlp.de) | LVermGeo RP | the near and middle-distance ground imagery there (`--imagery` source "de_rp", ahead of NAIP / USGS / Sentinel-2) | dl-de/by-2-0; re-verify before release | "(c) GeoBasis-DE / LVermGeoRP (2026), dl-de/by-2-0, http://www.lvermgeo.rlp.de [Daten bearbeitet]" | contribution |
| Hong Kong aerial photos (tile cache, mapapi.hkmapservice.gov.hk) | Lands Department, HKSAR Government | the near and middle-distance ground imagery there (`--imagery` source "hongkong", ahead of NAIP / USGS / Sentinel-2) | per the service (LandsD Imagery Map API, free; its notice "Aerial Photograph from Lands Department" is the credit; the API page also asks for the Lands Department logo on the map face, which the text credits do not show; re-verify before release) | "Aerial Photograph from Lands Department" | in use |
| New South Wales (Australia) orthophotos (tile cache, maps.six.nsw.gov.au) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "au_nsw", ahead of NAIP / USGS / Sentinel-2) | not confirmed: the dataset record of this service states "Creative Commons Attribution" (no version); the Spatial Portal's terms limit altering its products, and whether they cover this service is unclear *(verify)* | "(c) Spatial Services NSW (the dataset record states: Creative Commons Attribution), data changed" | in use |
| Tasmania (Australia) orthophotos (tile cache, services.thelist.tas.gov.au) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "au_tas", ahead of NAIP / USGS / Sentinel-2) | the service's copyright text states "Creative Commons BY-NC-ND 3.0 AU © State of Tasmania"; our use under it not confirmed *(verify)* | "theLIST orthophoto (the service states: Creative Commons BY-NC-ND 3.0 AU (c) State of Tasmania)" | in use |
| Ontario (Canada) orthophotos (WMS / ArcGIS export, ws.geoservices.lrc.gov.on.ca) | the publishing agency | the near and middle-distance ground imagery there (`--imagery` source "ontario", ahead of NAIP / USGS / Sentinel-2) | per the service (open or free reuse; docs/research/2026-10-10-us-state-imagery.md and imagery-sources-world.md; re-verify before release) | "Ontario GEO imagery (Open Government Licence - Ontario)" | in use |
| OSM US Layercake highways (GeoParquet, https://layercake.openstreetmap.us/layers/highways/) | OpenStreetMap US (Layercake); data by OpenStreetMap contributors | OpenStreetMap's road tags joined to Overture's road segments by way id (`server/osmtags.py`): lane counts, widths, speed limits, sidewalks, lighting, smoothness. Read in byte ranges, only the parts a map cell needs; cached with the map data | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) | in use (2026-10-22) |
| OSM US Layercake buildings (GeoParquet, https://layercake.openstreetmap.us/layers/buildings/) | OpenStreetMap US (Layercake); data by OpenStreetMap contributors | buildings' construction years (start_date), cut weekly into zoom-12 tiles (`tools/build_osm_building_years.py`) and joined to Overture's buildings by way id (`server/osmyears.py`): pre-war towers drawn in masonry, not glass | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) | built, not published yet (2026-11-14) |
| OSM US Layercake points of interest (GeoParquet, https://data.openstreetmap.us/layercake/pois.parquet) | OpenStreetMap US (Layercake); data by OpenStreetMap contributors | picnic tables, sites and grills (`server/picnicsource.py`) and, with the experimental "Trail and roadside landmarks" setting on, picnic huts, fire pits, wayside crosses and shrines, and memorials (`server/localpoi.py`; the models are Robitnik's, PR #1154, with the game's own textures). Read by range requests for the places visited | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) |
| LINZ Topo50 layers via the LINZ Data Service WFS (data.linz.govt.nz): NZ Fence Centrelines, NZ Shelter Belt Centrelines (Topo, 1:50k); read a 0.05 degree block at a time with the player's own free API key, only when a key is set | Land Information New Zealand (LINZ) | New Zealand's farm fences and shelter belts (`server/linz.py`, `server/nzfarm.py`); kept in the cache as small JSON files, data changed | CC BY 4.0 (the layers' own licence line; no licence link or credit wording was shown on the pages read 2026-12-21) | "Source: Land Information New Zealand (LINZ), Topo50 (CC BY 4.0), data changed" (in the credits line near the data, `server/credits.py` map:LINZ) | in use (2026-12-21) |
| OpenStreetMap mapped road areas (area:highway=* polygons, weekly z14 shards built from the planet by `tools/build_osm_road_areas.py`; data repo job `osmareas` prepared, not published yet) | OpenStreetMap contributors | the road system's audit of its surface against the mapped carriageway outlines and, behind `BNE_ROADSYS_AREAS=on`, the carriageway edges' targets (`server/osmareas.py`, `native/roadsys/src/areas.rs`) | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) | branch claude-areahighway (2026-11-23), off by default |
| OpenStreetMap railways (weekly shards, https://tecnagamer.github.io/BeamNG.Earth-data/rail/) | OpenStreetMap contributors; built weekly from the planet by github.com/TecnaGamer/BeamNG.Earth-data (`tools/build_rail_tags.py`) | railway tags joined to Overture's rail segments by way id (`server/railtags.py`): lines not built yet left out, disused and abandoned ones worn, gauge, level crossings' barriers and lights | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) | in use (2026-10-27) |
| Vägmärken C31, B1, A19, F2, F17, F18, T2, C1, B3, E1, E2, E9, E10 and E16 (`bne_se_signs.png`, `bne_se_signs2.png`, `tools/build_swedish_signs.py`, https://www.transportstyrelsen.se/sv/vagtrafik/trafikregler-och-vagmarken/vagmarken/, 2026-11-02) | Transportstyrelsen | the faces of Sweden's speed limit, give-way, moose warning, lane-end, separated-road, turning, no-entry, one-way, gångfartsområde, crossing and motorway signs | the signs are set out in Vägmärkesförordningen (2007:90); no reuse terms stated on the pages | Transportstyrelsen |
| Verkehrszeichen 205, 206, 215, 301, 306, 307 and Zusatzzeichen 1002-10 to 1002-24 (`bne_de_signs.png`, `tools/build_de_signs.py`), drawn from their construction: the sizes of the VwV-StVO (zu den §§ 39 bis 43 Rn. 13) and the Verkehrszeichenkatalog (VzKat, Stand 04/2025: Teil 3 Zeichen 206, Teil 7 Zeichen 1002) | BMDV (VwV-StVO, VzKat) / BASt | the faces of Germany's junction signs: give way, stop, roundabout, priority at the next junction, priority road and its end, the course of a bent priority road | amtliche Werke (§ 5 UrhG): no copyright | none required | branch (2026-11-06) |
| Verkehrszeichen 274.1 and 274.2, Tempo 30- and Tempo 20-Zone (`bne_de_zones.png`, `tools/build_de_signs.py`), drawn from their construction: the Verkehrszeichenkatalog's pictures (VzKat, Stand 04/2025: Teil 3 Zeichen 274.1, 274.2) and the sizes of the VwV-StVO (zu den §§ 39 bis 43 Rn. 13, 15, 17a); the Tempo 10 face, which the VzKat does not have (StVO § 45 Abs. 1d), drawn as its Tempo 20 | BMDV (VwV-StVO, VzKat) / BASt | the faces of Germany's zone signs, where a mapped 30 / 20 / 10 zone begins and ends | amtliche Werke (§ 5 UrhG): no copyright | none required | branch (2026-11-07) |
| Пътни знаци С7, А31, А32 and А33 (`server/bgsigns.py`, drawn by the code: the white board with a red chevron, the striped level crossing beacons), Д11 and Д12 (`server/townentry.py`: the place-name boards in black on white, the end board's red diagonal) and road markings (`server/markings.py` `_BG`), from Наредба № РД-02-21-1 от 23.11.2023 за сигнализация на пътищата с пътни знаци (ДВ 101/2023) and Наредба № 2 от 17.01.2001 за сигнализация на пътищата с пътна маркировка (to ДВ 32/2019) | Министерство на регионалното развитие и благоустройството (Bulgaria) | the shapes, colours, placement and spacing of Bulgaria's bend boards, populated-place signs and markings; the speed defaults from Закон за движението по пътищата чл. 21 (1) (`server/navgraph.py` `LEGAL_KMH`) | normative acts, which Bulgarian copyright law does not protect (Закон за авторското право и сродните му права, чл. 4, т. 1); nothing of the publications is redistributed | Наредба № РД-02-21-1 от 2023 г. | in use (country BG) |
| OpenStreetMap highway sign sources (weekly shards, https://tecnagamer.github.io/BeamNG.Earth-data/signs/) | OpenStreetMap contributors; built weekly from the planet by github.com/TecnaGamer/BeamNG.Earth-data (`tools/build_sign_tags.py`, cody196's PR #363 indexing) | the highway signs (`server/signstream.py`): exits' posted destinations and approaches (motorway_junction, link destination tags), overhead destinations (mainline destination tags, route relations' directions), Interstate mile references (highway=milestone) | ODbL 1.0 | "© OpenStreetMap contributors" (already in the map credit line) | dev (2026-10-28; shown once the data repo publishes signs/) |
| Znaki D-6, A-7 and B-33 (`bne_signs_vienna.color` cells 92 to 106, `tools/build_sign_atlas.py`), drawn from the Rozporządzenie Ministrów Infrastruktury oraz Spraw Wewnętrznych i Administracji w sprawie szczegółowych warunków technicznych dla znaków i sygnałów drogowych ..., załącznik nr 1 (tekst jednolity Dz.U. 2019 poz. 2311, https://api.sejm.gov.pl/eli/acts/DU/2019/2311/text.pdf, 2026-11-19): the construction drawings (rys. 9.1.7, 9.2.41, 9.4.9) and sizes (tabela 1.1); the digits of the signs' typeface (rys. 1.4.2) and D-6's pedestrian and zebra (rys. 5.2.6.1) traced from its pictures into `server/data/pl_sign_shapes.json` by `tools/trace_polish_signs.py` | Minister Infrastruktury (Dziennik Ustaw) | the faces of Poland's pedestrian crossing, give-way and speed limit signs | a normative act and official documents and materials are not subject to copyright (ustawa o prawie autorskim i prawach pokrewnych, art. 4 pkt 1 and 2) | none required | branch (2026-11-19) |
| RWB / RWBA 2000 pictograms (Wikimedia Commons, Category:RWB 2000 and Category:RWBA 2000; files listed in `tools/fonts/de_autobahn/SOURCE.md`, 2026-11-09) | Bundesanstalt für Straßenwesen catalogue data, converted by Commons contributors | the pictograms on the German Autobahn signs (exit, Kreuz/Dreieck, airport, ferry, industrial area, station, freight centre, stadium, P+R) | public domain (official works, Paragraph 5(1) UrhG) | none required | feature/de-autobahn-signs |
| U.S. Census Bureau TIGERweb, Generalized ACS 2024 "States 500K" | U.S. Census Bureau | the US state outlines the highway signs' styles look up (`server/sign_states.geojson`, `server/signstates.py`: state route shields, post spacing, portrait exit panels); simplified to ~300 m from cody196's PR #363 copy by `tools/build_sign_states.py`, the source query kept in the file | Public domain (a work of the US government) | none required | dev (2026-10-28) |
| FRA Highway-Rail Crossing Inventory (Form 71, current; https://data.transportation.gov/d/m2f8-22s6) | US Federal Railroad Administration | each US level crossing's gates, flashing lights and crossbucks, matched to the map's crossings (`server/fra.py`, `server/railways.py` crossing_props). Built weekly into per-region files by github.com/TecnaGamer/BeamNG.Earth-data (`tools/build_fra_shards.py`) and read from its GitHub Pages | Public domain (a work of the US government) | none required | in use (2026-10-27) |
| OSRM routing (FOSSGIS / project-osrm demo) | FOSSGIS e.V. / Project OSRM, on OpenStreetMap data | long-distance GPS | service terms (light, non-commercial use); data ODbL | "Routing: OSRM, © OpenStreetMap contributors" | planned |
| OSRM routing (routing.openstreetmap.de) | FOSSGIS e.V. (hosting), OSRM project; data by OpenStreetMap contributors | the GPS's whole-route planning (server/routing.py; the start and the destination are sent to it, one request per route / re-route) | FOSSGIS fair use (valid User-Agent, no bulk); OSRM BSD-2; data ODbL | "Routing: OSRM by FOSSGIS, © OpenStreetMap contributors" | in use (2026-10-14) |
| Photon geocoding (photon.komoot.io) | komoot (Photon); data by OpenStreetMap contributors | the world map's address / place search (server/geocode.py; the typed text and the player's position are sent to komoot). Not for the status bar's town names any more (those come from Overture's divisions, `server/placenames.py`, GitHub #602) | Photon fair-use terms; data ODbL | "Search: Photon by komoot, © OpenStreetMap contributors" (shown under the search results) | in use (2026-10-14); Nominatim not used (its policy forbids autocomplete) |
| Nominatim (nominatim.openstreetmap.org) | OpenStreetMap Foundation; data by OpenStreetMap contributors (ODbL) | the world map's street and address search on Enter (server/geocode.py) |
| Wikipedia and Wikidata search APIs | Wikimedia Foundation; Wikipedia text CC BY-SA, Wikidata CC0 | landmark names and coordinates in the world map's search, and server/superlatives_data.py (server/geocode.py, tools/build_superlatives.py) |
| OpenStreetMap category search via Overpass (`overpass-api.de`) | OpenStreetMap contributors | Nearby category destinations in the map search on Enter; the player's position, rounded to 0.01° (about 0.7 mi), is sent to Overpass; not terrain streaming (`server/geocode.py`, `server/search_categories.json`) | ODbL 1.0 | "Search: © OpenStreetMap contributors (Nominatim, Overpass, Photon), Wikipedia, Wikidata" (map search results) | in use |
| OpenStreetMap bus and trolleybus routes via Overpass (`overpass-api.de`) | OpenStreetMap contributors | The Bus lines window: the lines near the player, once per press of Find lines here; the player's position, rounded to 0.005° (about a third of a mile), is sent to Overpass (`server/buslines.py`; by Mob1K7105, PR #1483) | ODbL 1.0 | "Bus lines: © OpenStreetMap contributors (Overpass)" (the Bus lines window) | in use |
| Wikidata Query Service (`query.wikidata.org`) | Wikidata contributors / Wikimedia Foundation | Notable category destinations on Enter, class-family instances (P31/P279*) ranked by sitelinks | CC0 1.0 | "Wikidata" (map search results; credit voluntary) | in use |
| DB-IP IP to Country Lite (download.db-ip.com, monthly CSV) | DB-IP.com | the BeamNG.Earth server list service (`native/serverlist`): the country of each announcing server's address, for the flag in BeamMP's browser; downloaded by the service, never by the game | CC BY 4.0 | "IP Geolocation by DB-IP" (https://db-ip.com), on the BeamNG.Earth category button in BeamMP's browser | in use (2026-10-25) |
| GitHub raw content (raw.githubusercontent.com) | GitHub (Microsoft) | the update check (server/updates.py): the project's VERSION file on main, a few times a day at most; nothing about the player is sent beyond the request itself | GitHub terms of service | none needed | in use (2026-10-15) |
| 3D BAG (LoD 2.2 buildings, Netherlands) | 3DBAG (TU Delft 3D geoinformation group and 3DGI) | roof shapes, heights and directions measured from the roof faces (`server/threedbag.py`: the WFS layer BAG3D:lod22, api.3dbag.nl, one request per 250 m square, kept on disk; PR #977 by Vabian124) | CC BY 4.0 | "© 3DBAG by tudelft3d and 3DGI" | in use (2026-11-10) |
| NYC 3-D Building Model (2014, multipatch, https://s-media.nyc.gov/agencies/oti/DA_WISE_Multipatch.zip) and NYC Building Footprints (NYC Open Data 5zhs-2jue), reduced by `tools/build_nyc_massing.py` to stacked building parts per z14 map cell (`nycmassing/v1/` of BeamNG.Earth-data's Pages) | NYC Office of Technology and Innovation (formerly DoITT) | New York City: the setbacks of buildings 12 m and taller (a part per roof level), on the map's footprints that have no parts of their own; buildings gone, rebuilt since 2014 or of another height today left out (`server/nycmassing.py`, BNE_NYC_MASSING) | NYC Open Data terms of use (free use; the source credited); the records are changed data | "Buildings: NYC Office of Technology and Innovation, 3-D Building Model (2014); NYC Building Footprints" | dev (2026-11-10; shown once the data repo publishes nycmassing/) |
| NYS ITS orthoimagery 2024 (orthos.its.ny.gov, the "newyork" source) and NYC Building Footprints (NYC Open Data 5zhs-2jue), reduced by `tools/build_nyc_tanks.py` (`tools/tankdetect.py`) to rooftop water-tank points per z14 map cell (`nyctanks/v1/` of BeamNG.Earth-data's Pages) | NYS ITS Geospatial Services; NYC Office of Technology and Innovation | New York City: the rooftop water tanks where the aerial photo shows them (`server/nyctanks.py`, BNE_NYC_TANKS); the procedural ones elsewhere | NYS orthoimagery: public, credited; NYC Open Data terms of use (free use; the source credited); the points are derived data | "Rooftop tanks: NYS ITS orthoimagery (2024); NYC Building Footprints" | dev (2026-11-10; used once the data repo publishes nyctanks/) |
| German state LoD2 building models (NRW, Bavaria, Berlin, ...) | the state survey offices | building shapes and roofs | DL-DE Zero / DL-DE BY 2.0 / CC BY 4.0 per state (docs/LOD2_LICENCES.md) | per state | planned |
| PLATEAU 3D city models | Japan MLIT | building shapes and roofs | PLATEAU terms (CC BY 4.0 compatible) | "PLATEAU (MLIT)" | planned |
| DC Buildings 3D 2024 | DC Office of the CTO | benchmark near Baltimore | CC BY 4.0 | "DC OCTO" | planned (benchmark) |
| USGS 3DEP lidar point clouds | U.S. Geological Survey | building heights/roofs and canopy in the US | public domain | "USGS 3DEP" | planned |
| LiDAR HD | IGN France | buildings, canopy heights | Etalab Open Licence 2.0 | "IGN - LiDAR HD" | planned |
| Mapillary street-level imagery | Mapillary (Meta) | tuning the city generator against real photos | CC BY-SA 4.0, free API token | "Street-level imagery: Mapillary" | planned (reference) |
| LINZ aerial imagery (`s3://nz-imagery`, read once while developing; not downloaded by the game) | Toitū Te Whenua Land Information New Zealand | New Zealand's roof colour proportions (`NZ_ROOF_PAINTS`): 5,359 roofs in nine towns; only the proportions and median colours are in the code | CC BY 4.0 | "LINZ aerial imagery (CC BY 4.0)" | in use (2026-11-27) |
| Mapillary street-level imagery (viewed once while developing; no photos kept or distributed) | Mapillary (Meta) | New Zealand's wall colour and material proportions (`NZ_WALL_PAINTS`, `NZ_HOUSE_WALLS`, `NZ_HOUSE_BRICK`): noted by eye for 260 houses in nine towns' suburbs (colours from the 220 not brick) | photos CC BY-SA 4.0; viewing through the API for this use confirmed by Mapillary support (2026-11) | "Building colour proportions derived from street-level imagery on Mapillary (https://www.mapillary.com)" | in use (2026-11-28) |

### Instruction files the player supplies (experiment, off by default)

With `BNE_O3I_DIR` or `BNE_O3I_TERRAIN_DIR` set, the server reads an [open3dEarth](https://github.com/TecnaGamer/open3dEarth) site from a folder on the
player's PC. BeamNG.Earth neither ships nor downloads one. Each site has its own sources and licences, listed on its credits
page (`credits/index.html`); terrain files name theirs in each area's `index.json`, and the server shows it. Its building outlines and ids come from OpenStreetMap: **© OpenStreetMap contributors**, ODbL-1.0.
Whoever gives a site to others must pass on its credits and licences (docs/INSTRUCTION_FILES.md). The small site in
`server/tests/data/o3i` is made up for the tests and holds no map data.

## New Zealand aerial photos: licensors

The 274 photo flights in `server/nzortho_index.json.gz` (`server/nzortho.py`) are each licensed under CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/) by the licensors their own STAC collections in LINZ's bucket `nz-imagery` name (all
274 checked 2026-12-28; the names as written there). The data was changed: the photos are cut, scaled down, reprojected,
joined with other flights and other imagery, corrected in colour and brightness, and compressed again. The licensors, sorted:

- AAM NZ
- Auckland Council
- BOPLASS
- Buller District Council
- Canterbury Aerial Imagery Consortium (CAI)
- Carterton District Council
- Central Hawke's Bay District Council
- Central Otago District Council
- Christchurch City Council
- CoLAB
- Dunedin City Council
- Environment Canterbury
- Environment Southland
- Gisborne District Council
- Greater Wellington Regional Council
- Grey District Council
- Hamilton City Council
- Hastings District Council
- Hawke's Bay Local Authority Shared Services (HB LASS)
- Hawke's Bay Regional Council
- Hurunui District Council
- Hutt City Council
- Invercargill City Council
- Kāpiti Coast District Council
- Landpro
- Manawatū District Council
- Manawatū-Whanganui LASS
- Marlborough District Council
- Masterton District Council
- Napier City Council
- National Institute of Water and Atmospheric Research
- Nelson City Council
- New Plymouth City Council
- Northland Aerial Imagery Consortium (NAIC)
- Otago Regional Council
- Palmerston North City Council
- Porirua City Council
- Queenstown Lakes District Council
- Queenstown-Lakes District Council
- Rangitīkei District Council
- Selwyn District Council
- South Wairarapa District Council
- Taranaki Regional Consortium
- Taranaki Regional Council
- Tararua District Council
- Tasman District Council
- Taupō District Council
- Tauranga City Council
- Terralink International
- Thames-Coromandel District Council
- Timaru District Council
- Toitū Te Whenua Land Information New Zealand
- Upper Hutt City Council
- Waikato District Council
- Waikato Local Authority Shares Services Limited (Waikato LASS)
- Waikato Regional Aerial Photography Service (WRAPS)
- Waimakariri District Council
- Waimate District Council
- Wairoa District Council
- Wellington City Council
- West Coast Regional Council
- Westland District Council
- Whanganui District Council

## Audio assets

- `mod/beamng_earth/levels/beamng_earth/art/sound/rumble_strip.ogg`: original recording created and supplied by ProxyFirewall202, converted to mono OGG and cross-faded for looping. Copyright © ProxyFirewall202; permission granted to include and redistribute it as part of BeamNG.Earth. No standalone reuse license is granted. This file is not covered by the project's MIT license: leave it out if you reuse the code elsewhere.

## Software and libraries

| Software | Used for | Licence | Status |
|---|---|---|---|
| BeamNG.drive (BeamNG GmbH) | the game; its Lua API, engine, built-in MCP server, and stock assets referenced at runtime (never redistributed) | proprietary game; this is an unofficial fan mod | in use |
| Python 3 | companion server and tools | PSF License | in use |
| NumPy | terrain, mesh and imagery processing | BSD-3-Clause | in use |
| Pillow | image decoding and encoding | MIT-CMU (HPND) | in use |
| Unicode Character Database (Unicode, Inc.) | Earth Radio text normalization and hostname validation tables | Unicode-3.0 ([licence notice](native/radio/src/unicode_data.LICENSE)) | bundled |
| LuaJIT | offline tests of the mod's Lua | MIT | in use (tests) |
| GeographicLib (data files) | gravity model data | MIT (library) / NGA data public domain | in use |
| Leaflet | world map page | BSD-2-Clause | not used: the in-game world map (`EarthMap.vue`, `mapmath.js`) is our own code. Its tiles come from the imagery chain above (USGS, the Sentinel-2 packs, EOX Sentinel-2 cloudless 2016) through `server/maptiles.py` and show that same attribution, plus the EOX Terrain Light / Overlay layers above |
| DuckDB | reading Overture GeoParquet (`server/overture.py`; no extensions) | MIT | branch (feature/mapdata) |
| fsspec | the filesystem interface DuckDB reads the remote files through (`server/rangeread.py`) | BSD-3-Clause | branch (feature/mapdata) |
| Overpass Bold (`server/data/fonts/Overpass-Bold.ttf`, https://github.com/RedHatOfficial/Overpass) | the direction signs' lettering (`server/dirsigns.py`, drawn in the kernel) | SIL OFL 1.1 (Overpass Project Authors) | feature/direction-signs |
| DINish Medium and DINish Condensed Medium v4.007 (`tools/fonts/de_autobahn/`, https://github.com/playbeing/dinish) | the German Autobahn signs' lettering, a DIN 1451 lookalike (`tools/build_de_autobahn_atlas.py` -> `de_autobahn/de_letters_o.data.png`) | SIL OFL 1.1 (The DINish Project Authors; `de_autobahn/OFL.txt`) | feature/de-autobahn-signs |
| Fira Sans Condensed Medium (`server/data/fonts/FiraSansCondensed-Medium.ttf`, https://github.com/google/fonts/tree/main/ofl/firasanscondensed) | the direction signs' narrow face for long names | SIL OFL 1.1 (Mozilla Foundation, Telefonica S.A.) | feature/direction-signs |
| D-DIN and D-DIN Condensed (`server/data/fonts/D-DIN.ttf`, `D-DINCondensed.ttf`, Datto Inc., design Charles Nix; unmodified, https://github.com/amcchord/datto-d-din; also in `tools/fonts/town`) | the German town signs' lettering (Zeichen 310 / 311 in DIN-like letters, the Condensed for long names: `server/townentry.py`) | SIL OFL 1.1 (`server/data/fonts/D-DIN-OFL.txt`) | in use |
| fontdue, png (Rust crates in `native/earthfast`) | the direction signs' faces: glyph rasterising and PNG encoding (`dirsigns_face.rs`) | MIT / Apache-2.0 | feature/direction-signs |
| Overture divisions (`server/data/places_<release>.json.gz`, built by `tools/build_places.py`) and segment `routes` (map layer `road_routes`) | the direction signs' places, populations, English names and road numbers | ODbL-1.0, © OpenStreetMap contributors | feature/direction-signs |
| Roadgeek 2014 Series EEM (`tools/fonts/RG2014EEM.ttf`, release 3.1, https://github.com/sammdot/roadgeek-fonts) | the highway signs' lettering: baked into one opacity atlas (`sign_letters_o.data.png`, `server/sign_glyphs.json`) by `tools/build_sign_glyphs.py`; the font file itself only in the repository | MIT, Copyright (c) 2015 Sammi De Guzman (`tools/fonts/Roadgeek-LICENSE.txt`, also beside the atlas in the mod) | dev (2026-10-28) |
| D-DIN Bold (`tools/fonts/D-DIN-Bold.otf`, v1.0, sha256 b0f96a3730041605b139ca2d15e29a36c55e49058ba2b72ee4d09b5e4ca210c1), by Datto Inc. (design Charles Nix, Monotype), from Datto's release archive `D-DIN_complete-v1.0.zip`, SHA-512 7da1f4d5b4cd03f3d7ecc683f3a1398d9bc2ad5ea9c3f0d0ebdc6a9277d1eae4ac35f42087bcd4545c7716cc44f12a6d1e849d345e1aa6b2c8a5c463ee58ee3f: Datto's page (https://www.datto.com/fonts/d-din) no longer serves it, so the archive came from Fedora's lookaside cache (https://src.fedoraproject.org/repo/pkgs/rpms/d-din-fonts/D-DIN_complete-v1.0.zip/sha512/7da1f4d5b4cd03f3d7ecc683f3a1398d9bc2ad5ea9c3f0d0ebdc6a9277d1eae4ac35f42087bcd4545c7716cc44f12a6d1e849d345e1aa6b2c8a5c463ee58ee3f/D-DIN_complete-v1.0.zip), its SHA-512 the one Fedora's d-din-fonts package recorded for Datto's URL in 2017 (packaged by Neal Gompa of Datto) | the lettering of the German signs (Zeichen 206's STOP, DIN 1451): drawn into `bne_de_signs.png` by `tools/build_de_signs.py`; the font file itself only in the repository | SIL OFL 1.1, Copyright (C) 2017 Datto Inc. (`tools/fonts/D-DIN-OFL.txt`) | used (2026-11-06) |
| laz-rs (`laz` crate 0.13, https://github.com/tmontaigu/laz-rs) | decoding LAZ point clouds in the server's Rust module (`native/earthfast/src/roadz.rs`: 3DEP lidar for bridge decks) | Apache-2.0 | branch (2026-10-29) |
| RustCrypto `blake2` crate 0.10 (https://github.com/RustCrypto/hashes) | stable priorities for bounded distant traffic route selection (`native/earthfast/src/traffic.rs`) | MIT OR Apache-2.0 | branch (#565) |
| `base64` crate 0.23.1 (https://github.com/marshallpierce/rust-base64), RustCrypto `sha1` crate 0.10.7 (https://github.com/RustCrypto/hashes) | BeamMP plan sharing's wire text and item ids (`native/earthfast/src/mpwire/`) | MIT OR Apache-2.0 | #2169 |
| `zlib-rs` crate 0.6.8 (https://github.com/trifectatechfoundation/zlib-rs) | unpacks a shared BeamMP plan, bounded (`native/earthfast/src/mpwire/inflate.rs`) | Zlib | #2169 |
| Clarabel 0.11.1 (https://github.com/oxfordcontrol/Clarabel.rs) | native sparse constrained road, bridge and tunnel height profiles (`native/earthfast/src/carriageway_solver.rs`, QDLDL backend) | Apache-2.0 | carriageway solver |
| Intel ISPC Texture Compressor (https://github.com/GameTechDev/ISPCTextureCompressor) through `intel_tex_2` 0.5.0 (Traverse Research, https://github.com/Traverse-Research/intel-tex-rs-2; its prebuilt kernels) and `ispc_rt` 2.0.4 (https://github.com/Twinklebear/ispc-rs) | the far textures' and ground photos' BC1 blocks on the CPU (`native/earthfast/src/bc1fast.rs`) | MIT (ISPC Texture Compressor, ispc_rt) / MIT OR Apache-2.0 (intel_tex_2) | branch (2026-11-13) |
| pyosmium | the weekly OpenStreetMap shards' builders (`tools/build_rail_tags.py`, `build_lane_tags.py`, `build_sign_tags.py`), run in the data repo's GitHub Action only; not part of the app | BSD-2-Clause | in use (data repo) |
| Streets GL (https://github.com/StrandedKitty/streets-gl, `CurvedRoofBuilder`) | the domes' build ported to Rust (`native/earthfast/src/domes.rs`, called by `server/buildings.py` `_dome`): the dome's centre at the outline's centroid, or its pole of inaccessibility where the centroid lies outside it, and every corner joined to it up the dome's profile. Its licence notice is kept in full at the top of `domes.rs` | MIT, Copyright (c) 2020-2023 StrandedKitty | buildings-landmark-rules (2026-11-14) |
| Symphonia 0.6.1 (https://github.com/pdeljanov/Symphonia; crates symphonia, -core, -common, -metadata, -bundle-mp3, -codec-aac, -codec-vorbis, -format-ogg, -bundle-flac, unmodified from crates.io) | Earth Radio: decoding station streams (MP3, AAC, Ogg Vorbis, FLAC) in `native/weathersynth`'s live process (`native/radio/src/stream/decode.rs`) | MPL-2.0 (file-level copyleft; the source of every file is the published crate) | weathersynth release builds (Earth Radio R1 S6), off until the radio is turned on |
| rustls 0.23.46, rustls-webpki 0.103.16, ring 0.17.14, webpki-roots 1.0.11 (Mozilla's CA list) | Earth Radio: TLS to station streams in `native/weathersynth`'s live process (`native/radio/src/stream/http`) | Apache-2.0 / ISC / MIT (rustls), ISC (rustls-webpki), Apache-2.0 AND ISC (ring), CDLA-Permissive-2.0 (webpki-roots data) | weathersynth release builds (Earth Radio R1 S6), off until the radio is turned on |
| open3dEarth's reader, crates `o3e-reader`, `o3e-reader-host` and `o3e-terrain` (https://github.com/TecnaGamer/open3dEarth; exact copies in `native/o3i/vendor`, the commit and digests in its `SOURCE.json`) | reading open3dEarth instruction files from a folder the player chooses (`native/o3i`, `server/o3i.py`, `BNE_O3I_DIR`; docs/INSTRUCTION_FILES.md) | MIT, Copyright (c) 2026 Open3DEarth contributors (`native/o3i/vendor/LICENSE`) | experiment, off by default; not in a release yet |
| Rust crates of `native/o3i`: `brotli-decompressor` 4.0.3, `alloc-no-stdlib` 2.0.4, `alloc-stdlib` 0.2.4 (Dropbox); `libm` 0.2.16 (rust-lang); `sha2` 0.10.9, `digest` 0.10.7, `block-buffer` 0.10.4, `crypto-common` 0.1.7, `cpufeatures` 0.2.17 (RustCrypto); `generic-array` 0.14.7, `typenum` 1.20.1, `cfg-if` 1.0.5, `version_check` 0.9.5; on ARM computers `libc` 0.2.191 (rust-lang); unmodified from crates.io | unpacking and checking the instruction files | BSD-3-Clause OR MIT (brotli-decompressor), BSD-3-Clause (alloc-*), MIT (libm, generic-array), MIT OR Apache-2.0 (the others) | experiment, off by default; not in a release yet |
| Git, GitHub, GitHub CLI | version control and hosting | GPL-2.0 (git) / MIT (gh) | in use |

## Linux AppImage runtime

The Linux package uses the [AppImage type 2 runtime](https://github.com/AppImage/type2-runtime)
to mount or extract its filesystem and start the app. The [upstream notice](https://github.com/AppImage/type2-runtime/blob/fedfad5/LICENSE)
includes the libraries linked into the runtime.

```text
MIT License

Copyright (c) 2004-23 probonopd

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

The AppImage runtime executable contains statically linked code from
the following third party libraries, which are licensed under
the following terms:

* musl libc, licensed under the terms of
  https://git.musl-libc.org/cgit/musl/tree/COPYRIGHT
* libfuse, licensed under the terms of
  https://github.com/libfuse/libfuse/blob/master/LGPL2.txt
* squashfuse, licensed under the terms of
  https://github.com/vasi/squashfuse/blob/master/LICENSE
* libzstd, licensed under the terms of
  https://github.com/facebook/zstd/blob/dev/LICENSE
* zlib, licensed under the terms of
  https://zlib.net/zlib_license.html
```

## Tools

- **Claude Code** (Anthropic): the AI coding assistant that designed, wrote and tested most of the code
  and research in this repository together with the project owner.
- BeamNG's built-in MCP server (Options > Advanced) for in-game probes and automated test drives.

## References and inspiration (consulted, nothing redistributed)

- [Western Power, Distribution Construction Standards Handbook, Part 8, drawings S08 and S09](https://www.westernpower.com.au/49cc92/siteassets/documents/documents-and-policies/distribution-construction-standards-handbook/distribution-construction-standards-handbook-part-8-streetlighting.pdf#page=12) and the [Main Roads WA Lighting Design Guideline](https://www.mainroads.wa.gov.au/technical-commercial/technical-library/road-traffic-engineering/roadside-items/lighting-design-guideline/) informed the silhouettes and heights of the original Australian streetlight meshes in `tools/build_city_lamps.py`.

- Mapillary street-level photos (© Mapillary contributors, CC BY-SA 4.0), through the Mapillary API with
  the user's own token, as references for street-level comparison (tools/streetview.py; kept local, not
  redistributed).
- USGS NAIP orthoimagery (U.S. Department of Agriculture / USGS, public domain), through the USGS
  ImageServer, as bird's-eye references for road and intersection geometry (tools/ortho_naip.py,
  tools/ortho_overlay.py; kept local).

- BeamNG's official levels (West Coast USA, Johnson Valley, Utah, Italy, East Coast USA, Jungle Rock
  Island, Hirochi Raceway) as look references and stock-asset sources per biome (docs/ROADMAP.md). The
  ground cover uses Hirochi Raceway's and West Coast USA's grass and scrub definitions and materials,
  read from the player's own game install at runtime (nothing copied into the mod), and so are the road
  materials (West Coast USA's asphalt strip, sidewalks, gutters and lines; Johnson Valley's dirt road
  tracks; Italy's cobblestone; West Coast USA's curbs and sidewalk1 on our sidewalk meshes; Driver
  Training's metal grid drain).
- Torque3D (open-source engine BeamNG derives from) source code and docs, for engine behaviour.
- The German junction signs' proportions (`tools/build_de_signs.py`): the borders, symbols and lettering measured
  off Wikimedia Commons' public-domain renderings of Zeichen 205, 206, 215, 301, 306, 307 and Zusatzzeichen 1002-10
  (Mediatus, Andreas 06; PD-GermanGov) and vzkat.de's private reproduction of the VzKat (04/2025), whose pictures'
  flat colours are the faces' (nothing copied: the faces are drawn from the numbers); the zone signs' the same way,
  off the renderings of Zeichen 274.1, 274.2, 274.1-20 and 274.2-20 (Mediatus; PD-GermanGov, PD-VzKat) and vzkat.de's
  274.1 and 274.2.
- Sebastien Hillaire, "A Scalable and Production Ready Sky and Atmosphere Rendering Technique" (2020),
  the model behind the game's 0.39 sky (for the horizon matching work).
- Open-source projects studied for generation methods: OSM2World, Blosm (blender-osm), Streets GL,
  vts-geospatial, OSRM, Valhalla.
- Popular off-road and rock-crawling trails and their public photos/videos as tuning references for
  terrain and surface generation (e.g. Moab's trails, the Rubicon Trail, Johnson Valley's Hammers);
  see docs/ROADMAP.md. Only used to judge the look; no imagery from them is shipped.
- NAIP flight specifications (sun elevation rules) for the de-shadowing sun fit.
- BeamNG maps built from real lidar, as drive-and-compare references only: "Pikes Peak - LIDAR Edition"
  and "Road Atlanta - LIDAR Edition" (Ewanc), "Mount Coot-tha" (B25Mitch), "Sangerhausen"
  (ElTacoLoco), "Roane County" (bob.blunderton).
- "Polish Roads" by mcct (BeamNG resource 5846, summer and winter versions) and MuYe's video "They
  Added Seasons To BeamNG": visual reference for winter roads, snow, plowing and road surface quality
  by road use. Its assets are not used (the author does not allow reuse).
- The project owner's own knowledge of Fells Point, Baltimore, and their in-game reports.
- Photo benchmark (docs/PLACES.md, docs/benchmarks.json `whitney_photo_south`): "A346, from summit
  of Mount Whitney, California, USA, 2011" by Brian W. Schaller, Wikimedia Commons, CC BY-NC-SA 4.0
  / Free Art License 1.3. Linked, never copied into the repository; only our own renders of the same
  view are kept.
- ICAO Annex 14 Volume I (Aerodrome Design and Operations), FAA Advisory Circulars 150/5300-13B (Airport
  Design) and 150/5340-1M (Standards for Airport Markings): the runway grading limits and marking dimensions of
  `server/runwaygeom.py` and `server/runwaymarks.py` (numbers only; nothing copied).
- BeamNG.drive's `art/groundmodels.json` (in `gameengine.zip`): the ground model names runway surfaces map to
  (read, not redistributed).
- Z. Wang, A. C. Bovik, H. R. Sheikh, E. P. Simoncelli, "Image quality assessment: from error
  visibility to structural similarity", IEEE Trans. Image Processing 13(4), 2004: the SSIM measure
  `tools/benchmark.py compare` uses (own NumPy implementation).

## User mods mentioned in the docs (not part of BeamNG.Earth)

BWM_Weather, TAA Standalone, PerformanceTweaker, Enhanced Vehicle FX, Realistic Driver Camera,
Dynamic Damage Particles, Dynamic Scratches, SparkMod: other authors' mods the project owner uses;
BeamNG.Earth only coexists with them (e.g. the weather module backs off when BWM_Weather drives the
weather). The pause-menu integration follows the pattern of the TAA Standalone mod.

- **Clouds seen from space:** We acknowledge the use of imagery provided by services from NASA's Global Imagery Browse Services (GIBS), part of NASA's Earth Science Data and Information System (ESDIS) (VIIRS SNPP Corrected Reflectance, true colour; public domain).
## European infrastructure experiment v4 (opt-in)

- Original procedural European pole/delineator/chevron meshes and shared sign
  renderer: see `tools/build_european_infrastructure.py` and `server/europeinfra.py`.
  User-provided comparison maps/photos are visual references only; not redistributed.
- European locality names: Overture Maps 2026-09-23.1, © OpenStreetMap contributors;
  Esri Community Maps and Maps Entity Variant Names CC0 inputs. Derivative ODbL 1.0.
  See `server/data/europe_places.NOTICE.md` for source, selection, licence and hashes.
- Québec: Statistics Canada 2021 province cartographic boundaries, service
  generalisation 10 m, adapted under Statistics Canada Open Licence. See
  `server/data/quebec_bounds.NOTICE.md`. No Statistics Canada endorsement implied.
- Expanded DejaVu Sans Bold atlas (Latin/Greek/Cyrillic/Armenian/Georgian): retains
  `tools/fonts/DejaVu-LICENSE.txt`; white glyph atlas also used for ARRÊT and DUR.

## State welcome and recreation boards (wyo-backroads, PRs #1117 / #1118)

- State welcome faces: photographs from Wikimedia Commons (CC0, CC BY and CC BY-SA, one author per state), cropped,
  perspective-rectified and stored as DDS textures; each face's author, source and licence are in
  `server/data/welcome/ATTRIBUTION.md`. These images keep their own licences (not MIT); the CC BY-SA faces are
  shared under the same licence. States without such a photo get a lettered board drawn by the server.
- Brown recreation, park and forest entrance boards: original procedural geometry and the existing guide lettering;
  their agency badges are simple drawn shapes (no NPS arrowhead or Forest Service shield). Names come from the map
  data (Overture Maps, © OpenStreetMap contributors, ODbL).

## Weather sounds (bundled, weather phase B and the recorded mix)

The sounds are in `mod/beamng_earth/levels/beamng_earth/art/sound/weather/`; how each was made, its seed and its
loudness are in `SOURCES.md` there.

- **The Generated rain and thunder (`bne_rain_<kind>` without `_rec_`, `bne_thunder_<class>N`, the defaults):** generated, no
  third-party audio. BeamNG.Earth's own synthesiser, `native/weathersynth` (Rust, MIT, like the rest of the
  repository), renders the thunder from a physical model of a lightning channel and the rain from drop impacts and
  bubbles. Its only outside code is the `libm` crate (MIT) and ffmpeg's libvorbis encoder for the Ogg
  files.
- **The Recorded thunder (`bne_thunder_rec_<class>N`, the Weather page's Thunder sound: Recorded), and the live
  Recorded thunder:** short pieces ("grains") of the field recordings below, released under Creative Commons Zero
  (CC0 1.0, public domain dedication) on Freesound. CC0 needs no attribution; we credit the recordists anyway, with
  thanks. Each recording was cut into grains, its background (rain, wind, hiss) subtracted, and levelled
  (`native/weathersynth/assets/grains/`); weathersynth layers and spaces them. Licences were checked on each sound
  page on the date shown.

| Freesound sound | title | recordist | licence | checked | grains |
|---|---|---|---|---|---|
| [719552](https://freesound.org/s/719552/) | Thunder -  (Rumble) | betostado99 | CC0 1.0 | 2026-11-25 | 3 (mid_body, mid_roll) |
| [347854](https://freesound.org/s/347854/) | thunder crack 2.wav | cognito perceptu | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [536902](https://freesound.org/s/536902/) | thunder sharp crack approaching.wav | cognito perceptu | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [486253](https://freesound.org/s/486253/) | R22-13-Classic Thunder Strike.wav | craigsmith | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [414064](https://freesound.org/s/414064/) | Distant Thunder isolated.wav | dr19 | CC0 1.0 | 2026-11-25 | 3 (far_roll) |
| [523905](https://freesound.org/s/523905/) | Lightning Strike.mp3 | fattirewhitey | CC0 1.0 | 2026-11-25 | 2 (body, crack) |
| [534023](https://freesound.org/s/534023/) | Thunderclap | Fission9 | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [242735](https://freesound.org/s/242735/) | thunder | hifijohn | CC0 1.0 | 2026-11-25 | 3 (mid_body, mid_roll) |
| [338088](https://freesound.org/s/338088/) | Thunder Clap 4 | jzielke011 | CC0 1.0 | 2026-11-25 | 7 (body, clap, crack, roll) |
| [760214](https://freesound.org/s/760214/) | Thunder Clap And Rumble #7 | Kinoton | CC0 1.0 | 2026-11-25 | 7 (body, clap, crack, roll) |
| [760216](https://freesound.org/s/760216/) | Thunder Clap And Rumble #9 | Kinoton | CC0 1.0 | 2026-11-25 | 7 (body, clap, crack, roll) |
| [439550](https://freesound.org/s/439550/) | Single huge clap of thunder | richwise | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [458015](https://freesound.org/s/458015/) | big thunder clap | seth-m | CC0 1.0 | 2026-11-25 | 6 (body, clap, crack, roll) |
| [336314](https://freesound.org/s/336314/) | 06/10/2014 close lightning strike | supercell10 | CC0 1.0 | 2026-11-25 | 2 (body, crack) |
| [653664](https://freesound.org/s/653664/) | STE-050-quiet rumble thunder.wav | tams_kp | CC0 1.0 | 2026-11-25 | 1 (mid_body) |
| [240230](https://freesound.org/s/240230/) | Thunder clap # 1.wav | the_yura | CC0 1.0 | 2026-11-25 | 2 (body, crack) |
| [240664](https://freesound.org/s/240664/) | MS_Thunderclap Davos Laret.wav | Thomas Bruderer | CC0 1.0 | 2026-11-25 | 5 (body, clap, crack) |
| [717907](https://freesound.org/s/717907/) | 230713 Thunder, close crack crash big, mixpre6 AT875r EM272s, Stratford ON 2am | TRP | CC0 1.0 | 2026-11-25 | 6 (body, clap, crack, roll) |
| [717909](https://freesound.org/s/717909/) | 230724 Thunder, close crack light rain, mixpreroof, Toronto 5pm | TRP | CC0 1.0 | 2026-11-25 | 2 (body, crack) |
| [574387](https://freesound.org/s/574387/) | Rolling thunder closer ms 77mel 190903.flac | TRP | CC0 1.0 | 2026-11-25 | 3 (mid_body, mid_roll) |
| [616980](https://freesound.org/s/616980/) | 210724 Thunder, single rolling, rain, STRATFORD 10pm.wav | TRP | CC0 1.0 | 2026-11-25 | 3 (mid_body, mid_roll) |
| [253953](https://freesound.org/s/253953/) | Thunder 1 | Yoyodaman234 | CC0 1.0 | 2026-11-25 | 7 (body, clap, crack, roll) |
| [267550](https://freesound.org/s/267550/) | Thunder3 | Yoyodaman234 | CC0 1.0 | 2026-11-25 | 3 (far_roll) |

23 recordings, 97 grains, 173.1 s. Source files: the Freesound originals (downloaded 2026-11-25, aligned to the screened previews, every grain checked: normalised correlation >= 0.999, lag 0); each grain's source sha256 is in manifest.json.

- **The Recorded rain, the Recorded wind and the hail (`bne_rain_rec_*`, `bne_wind_light/moderate/strong`, `bne_hail`;
  the Weather page's Rain sound and Wind sound: Recorded; the hail always), and the live Recorded rain:** stretches
  of the field recordings below, released under Creative Commons Zero (CC0 1.0, public domain dedication) on
  Freesound. CC0 needs no attribution; we credit the recordists anyway, with thanks. Each recording was screened in
  5 s windows (thunder, traffic, voices, birds, hum, clipping, patter in the wind), its clean stretches cut,
  high-passed and levelled, never denoised; weathersynth's texture renderer crossfades them into loops (`texmix.rs`),
  the hail as single ice hits cut from the hail takes over a little of the rain. Licences were checked on each sound
  page on the date shown.
- **The Generated wind and the drips (`bne_wind_gen_*`, `bne_drips_1/2/3`):** generated by weathersynth (`windsynth.rs`:
  gusts, rumble, whistling off wires and edges, tree roar; the drips from its rain drop model), no third-party audio.

| Freesound sound | title | recordist | licence | checked | used in |
|---|---|---|---|---|---|
| [708557](https://freesound.org/s/708557/) | Moderate_rain_ext | AMCINGSOUNDS | CC0 1.0 | 2026-11-25 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [640655](https://freesound.org/s/640655/) | Soft rain.WAV | barkenov | CC0 1.0 | 2026-11-26 | bne_rain_rec_light.ogg |
| [651189](https://freesound.org/s/651189/) | Heavy Rain Regen Starkregen Raining Atmosphere Ambient Forest Wald | Borgory | CC0 1.0 | 2026-11-26 | bne_rain_rec_heavy.ogg |
| [855678](https://freesound.org/s/855678/) | Rain_insideCar | Brikaro | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_heavy.ogg |
| [838007](https://freesound.org/s/838007/) | rain variations on car 1 | bruno.auzet | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof.ogg, bne_rain_rec_roof_cabin.ogg, bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_heavy.ogg, bne_rain_rec_roof_light.ogg |
| [838008](https://freesound.org/s/838008/) | rain variations on car 2 | bruno.auzet | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof.ogg, bne_rain_rec_roof_cabin.ogg, bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_heavy.ogg, bne_rain_rec_roof_light.ogg |
| [870823](https://freesound.org/s/870823/) | Rain, Heavy in Woods | CHallSmith | CC0 1.0 | 2026-11-26 | bne_rain_rec_heavy.ogg |
| [488363](https://freesound.org/s/488363/) | Heavy Rain on Car Roof Thirroul SLC North Carpark - Hooke Verse binaural.wav | ChrisHancock | CC0 1.0 | 2026-11-26 | bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_heavy.ogg |
| [672703](https://freesound.org/s/672703/) | Rain on the roof of car inside 5 | Cinetony | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof.ogg, bne_rain_rec_roof_cabin.ogg |
| [851610](https://freesound.org/s/851610/) | Hail Storm | codgold2 | CC0 1.0 | 2026-11-26 | bne_hail.ogg |
| [352281](https://freesound.org/s/352281/) | Hail Stones hitting tin | corkyburger | CC0 1.0 | 2026-11-26 | bne_hail.ogg |
| [192441](https://freesound.org/s/192441/) | Light rain to drizzle | CraigSnedeker | CC0 1.0 | 2026-11-25 | bne_rain_rec_light.ogg |
| [448125](https://freesound.org/s/448125/) | Inside a car in the rain | derjuli | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_heavy.ogg, bne_rain_rec_roof_light.ogg |
| [567564](https://freesound.org/s/567564/) | Medium Rain Under Porch | e9118586020 | CC0 1.0 | 2026-11-25 | bne_rain_rec_muffled_open.ogg |
| [110919](https://freesound.org/s/110919/) | Forest in Tierra del Fuego (Argentina). Trees are cracking, wind is strong... | felix.blume | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [167684](https://freesound.org/s/167684/) | Strong wind blowing in the plain in Anatolia (Turkey) | felix.blume | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [215853](https://freesound.org/s/215853/) | Wind blowing in dry grass, in a field in Texas, USA. | felix.blume | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [217506](https://freesound.org/s/217506/) | Wind blowing in a field in Texas, USA | felix.blume | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [655504](https://freesound.org/s/655504/) | Light rain and thunderstorm. Rain drops with slight bird singing, road traffic far away in a field in Dekalb, Illinois suburbs. | felix.blume | CC0 1.0 | 2026-11-26 | bne_rain_rec_light.ogg |
| [818934](https://freesound.org/s/818934/) | woodlands downpour Ekelund part 3 | forestfjord | CC0 1.0 | 2026-11-25 | bne_rain_rec_heavy.ogg |
| [536843](https://freesound.org/s/536843/) | rain in the forest atmo field recording | Garuda1982 | CC0 1.0 | 2026-11-26 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [757474](https://freesound.org/s/757474/) | Strong Wind in Trees with Suburban Atmosphere | Garuda1982 | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [553733](https://freesound.org/s/553733/) | wind open field | Globofonia | CC0 1.0 | 2026-11-26 | bne_wind_moderate.ogg |
| [243586](https://freesound.org/s/243586/) | heavy-rain_outside_2014.wav | jalbrecht_d | CC0 1.0 | 2026-11-26 | bne_rain_rec_heavy.ogg |
| [704395](https://freesound.org/s/704395/) | Rain at night medium.wav | jgxxx | CC0 1.0 | 2026-11-26 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [440514](https://freesound.org/s/440514/) | 180916-103446 Typhoon.wav | jumpbug99 | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [571965](https://freesound.org/s/571965/) | Rain next door.wav | Kosmoso | CC0 1.0 | 2026-11-26 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [454360](https://freesound.org/s/454360/) | wind light calm soft breeze deep big gusty.flac | kyles | CC0 1.0 | 2026-11-26 | bne_wind_light.ogg |
| [454373](https://freesound.org/s/454373/) | wind strong winter through big maple trees with no leaves in suburbs BIG Montreal, Canada.flac | kyles | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [849916](https://freesound.org/s/849916/) | Light Rain inside a car, driver seat | leocb | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_light.ogg |
| [607070](https://freesound.org/s/607070/) | Light rain | morsine | CC0 1.0 | 2026-11-25 | bne_rain_rec_light.ogg |
| [849019](https://freesound.org/s/849019/) | Hail_car_indoor | nicotep | CC0 1.0 | 2026-11-26 | bne_hail.ogg |
| [162448](https://freesound.org/s/162448/) | Drops Of Rain Inside a Car | philipecp | CC0 1.0 | 2026-11-26 | bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_light.ogg |
| [849799](https://freesound.org/s/849799/) | Rain falling - Awning | prtsfr | CC0 1.0 | 2026-11-25 | bne_rain_rec_muffled_open.ogg |
| [162572](https://freesound.org/s/162572/) | Mild rain | remcovs | CC0 1.0 | 2026-11-26 | bne_rain_rec_light.ogg |
| [499791](https://freesound.org/s/499791/) | Rain as heard from inside parked car | richwise | CC0 1.0 | 2026-11-26 | bne_rain_rec_roof.ogg, bne_rain_rec_roof_cabin.ogg, bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_heavy.ogg, bne_rain_rec_roof_light.ogg |
| [505473](https://freesound.org/s/505473/) | Storm Force Winds #1 | richwise | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [522901](https://freesound.org/s/522901/) | Heavy rain from inside car | richwise | CC0 1.0 | 2026-11-26 | bne_rain_rec_roof_cabin_heavy.ogg, bne_rain_rec_roof_heavy.ogg |
| [502523](https://freesound.org/s/502523/) | Stormy winds through the trees.mp3 | Simon Spiers | CC0 1.0 | 2026-11-26 | bne_wind_strong.ogg |
| [555321](https://freesound.org/s/555321/) | Rain.wav | theStorm666 | CC0 1.0 | 2026-11-25 | bne_rain_rec_light.ogg |
| [157433](https://freesound.org/s/157433/) | Medium Rain.aif | timgormly | CC0 1.0 | 2026-11-25 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [18413](https://freesound.org/s/18413/) | tg_on windshield from inside car.wav | Tristan | CC0 1.0 | 2026-11-25 | bne_rain_rec_roof_cabin_light.ogg, bne_rain_rec_roof_light.ogg |
| [573336](https://freesound.org/s/573336/) | Medium Rain Ambience_edlarez_vsnr.wav | visionear | CC0 1.0 | 2026-11-25 | bne_hail.ogg, bne_rain_rec_medium.ogg, bne_rain_rec_muffled.ogg |
| [467173](https://freesound.org/s/467173/) | FIELD_LA Rain_Park_Under stone bridge_04.wav | WilliamJMeyer | CC0 1.0 | 2026-11-26 | bne_rain_rec_muffled_open.ogg |

44 recordings. Source files: the Freesound originals (downloaded 2026-11-25 and 2026-11-26, each checked
against its sha256 before decoding); each block's source, time span and level are in weathersynth's bank manifest.

The lightning bolts, the cloud glow and the rain streak textures and meshes are original (tools/make_weather_assets.py,
MIT).

## Dynamic cliffs

| Set | Source and redistribution information |
| --- | --- |
| Natural cliffs / shared rock grain | Poly Haven CC0 scans; [notice](server/data/cliff_natural.NOTICE.md) |
| Limestone | Austint30, CC0; OpenAI image generation through ChatGPT/Codex, offline authored PBR; [notice and record limitations](server/data/cliff_limestone.NOTICE.md) |
| Arid rock | Austint30, CC0; OpenAI image generation through ChatGPT/Codex, overlapping patch assembly; [notice and record limitations](server/data/cliff_arid.NOTICE.md) |
| Canyon rock | Austint30, CC0; OpenAI image generation through ChatGPT/Codex, overlapping patch assembly; [notice and record limitations](server/data/cliff_canyon.NOTICE.md) |
| Height / transition references | Scan-derived and authored numeric data; [sources and hashes](server/data/cliff_references.NOTICE.md) |

Stock BeamNG rock models and contact-detail maps are read from the player's own
installation. They and their derivatives are not redistributed in this repository
or the optional texture pack.

## Live air traffic (bundled, off by default)

Built in from **devo343**'s [Live Air Traffic add-on](https://github.com/TecnaGamer/BeamNG.Earth/pull/1580) (2.10.3),
used with the author's permission (confirmed by the project owner, 2026-11-27): its aircraft prediction, lights,
contrails, sounds, follow and seat cameras, the airline colour schemes, the 25 airframe models and their gear, cabins,
propellers, rotors and letters (made by the author's own model generator), and the synthesised engine sounds. Our
changes: the fetching moved into the app (no companion window), the models got detail levels and one tinted livery
each (`tools/build_airtraffic_shapes.py`), the sounds were re-made from the author's synthesiser and stored as OGG
(`tools/build_airtraffic_sounds.py`), contrails follow the real weather.

| What | Source | Licence / terms |
|---|---|---|
| Aircraft positions (first choice) | [adsb.lol](https://adsb.lol), from its volunteer feeders | Open Database License (ODbL): "Aircraft data © adsb.lol contributors (ODbL)" |
| Aircraft positions (stand-in while adsb.lol is busy) | [airplanes.live](https://airplanes.live) | its terms: free, non-commercial, no uptime guarantee; credited in game |
| Aircraft positions (stand-in while adsb.lol is busy) | [adsb.fi](https://adsb.fi) | its terms: personal, non-commercial use, a credit with a link to https://adsb.fi (in game and here) |
| Flight routes (only with Flight routes on) | [adsbdb.com](https://www.adsbdb.com) | kept in memory only, never saved (its routes may not be copied into other databases) |
| Close-up jet sound (`lat_jet_close.ogg`) | [Pixabay](https://pixabay.com), "big plane sound effect" by tanweraman, made into a 15 s loop by devo343 | Pixabay Content License (use inside a project allowed); credited here |
| Every other aircraft sound | synthesised by devo343's generator (seeded numpy), ported to `tools/build_airtraffic_sounds.py` | the add-on's, with permission |
| Letters painted on the followed aircraft | outlines from DejaVu Sans Bold, by devo343's glyph generator | DejaVu fonts licence (free) |

The add-on's distant-jet recording (`lat_jet_distant.wav`) is **not** included (its source's terms forbid hosting it
elsewhere); the add-on's own synthesised distant-jet sound is used instead.

If you can, support these networks by feeding them with an ADS-B receiver.

## Traffic driver styles (bundled, off by default)

Built in from the add-on Traffic Driver Styles by yungdmize (PR #1620; docs/TRAFFIC_STYLES.md).

| What | Source | Used for | Licence | Attribution | Status |
|---|---|---|---|---|---|
| OpenStreetMap speed cameras in Russia (`highway=speed_camera`), one Overpass API export (2026-11-29) kept as `mod/beamng_earth/lua/ge/extensions/beamngEarth/trafficstyles/data/cameras_ru.csv` (lat, lon, maxspeed, direction) with the query of the maintainer tool `tools/update_cameras.py`; [notice](mod/beamng_earth/lua/ge/extensions/beamngEarth/trafficstyles/data/NOTICE.md) | OpenStreetMap contributors | traffic slowing for speed cameras, the player's camera warning (`trafficstyles/cameras.lua`; read offline, no requests while playing) | ODbL 1.0 (https://opendatacommons.org/licenses/odbl/1-0/, https://www.openstreetmap.org/copyright): `cameras_ru.csv` is a derived database of OpenStreetMap and is itself available under the ODbL | "© OpenStreetMap contributors" (the styles window, next to the cameras) | branch |

## JPEG encoding in the companion server

The native encoder uses libjpeg-turbo 3.1.0 through turbojpeg-sys 1.2.0.
This software is based in part on the work of the Independent JPEG Group.

Copyright (C)2009-2024 D. R. Commander.  All Rights Reserved.<br>
Copyright (C)2015 Viktor Szathmáry.  All Rights Reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

- Redistributions of source code must retain the above copyright notice,
  this list of conditions and the following disclaimer.
- Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.
- Neither the name of the libjpeg-turbo Project nor the names of its
  contributors may be used to endorse or promote products derived from this
  software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS",
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT HOLDERS OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.

## Nationwide highway shield library

- State-specific numberless shield templates: 87 imported public-domain source
  drawings plus Wyoming's existing public-domain adaptation. Individual source
  files, authors, checksums and license records are in
  `server/data/shields/artwork_sources.json` and `NOTICE.md`.
- Wide Minnesota template: **MN-blank wide.svg**, **Taniya Wilburn**, adapted
  under **CC BY-SA 4.0**. Source:
  https://commons.wikimedia.org/wiki/File:MN-blank_wide.svg ; license:
  https://creativecommons.org/licenses/by-sa/4.0/ . Changes include resizing,
  layout and generated number compositing; Minnesota-wide derivative graphics
  retain that license. Full attribution/change notice: `server/data/shields/NOTICE.md`.
- Runtime road-route relation/way index: **© OpenStreetMap contributors**,
  **ODbL-1.0**, downloaded from the BeamNG.Earth-data weekly build. Its public
  `routes/manifest.json` records the dated planet source, database checksum,
  membership counts and build provenance. The application ships no database
  or pinned membership manifest.

- Wyoming numberless shield artwork: adaptation of Wikimedia Commons
  [WY-210.svg](https://commons.wikimedia.org/wiki/File:WY-210.svg) by Vishwin60,
  identified there as public domain (PD MUTCD WY). Includes the bucking horse
  and rider. Source, build and license notes: `server/data/shields/NOTICE.md`.
- Wyoming route station test fixture (excluded from player packages): **© OpenStreetMap contributors**,
  ODbL-1.0; the JSON header records its snapshot timestamp and source hash.
- The generated number textures reuse Roadgeek 2014 Series EEM 3.1 (MIT);
  the font notice is retained in `server/data/shields/Roadgeek-LICENSE.txt`.

## JPEG decoding in the world server

The satellite texture decoder in `native/earthfast/src/fartex.rs` uses
[zune-jpeg 0.5.15 and zune-core 0.5.1](https://github.com/etemesi254/zune-image).
Both crates offer a choice of MIT, Apache-2.0 or Zlib. Their shared MIT notice follows.

```text
MIT License

Copyright (c) zune-image developers

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Zstandard compression in the world server

The compressed shape reader and writer in `native/earthfast/src/cdaez.rs` use
[zstd 0.13.4, zstd-safe 7.4.0 and zstd-sys 2.1.2+zstd.1.5.7](https://github.com/gyscos/zstd-rs).
All three Rust crates carry the following BSD-3-Clause notice.

```text
BSD 3-Clause License

Copyright (c) 2026, Alexandre Bury

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

The generated bindings and the bundled [Zstandard 1.5.7](https://github.com/facebook/zstd)
library also carry this notice.

```text
The auto-generated bindings are under the 3-clause BSD license:

BSD License

For Zstandard software

Copyright (c) Meta Platforms, Inc. and affiliates. All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

 * Neither the name Facebook, nor Meta, nor the names of its contributors may
   be used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Portable maths in the world server and weather synthesizer

Both `earthfast` and `weathersynth` use [libm 0.2.16](https://crates.io/crates/libm/0.2.16).
The complete upstream licence file includes the notices for individual routines.

```text
rust-lang/libm as a whole is available for use under the MIT license:

------------------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
------------------------------------------------------------------------------

As a contributor, you agree that your code can be used under either the MIT
license or the Apache-2.0 license:

------------------------------------------------------------------------------
                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
------------------------------------------------------------------------------

This Rust library contains the following copyrights:

    Copyright (c) 2018 Jorge Aparicio

Portions of this software are derived from third-party works licensed under
terms compatible with the above MIT license:

* musl libc https://www.musl-libc.org/. This library contains the following
  copyright:

      Copyright © 2005-2020 Rich Felker, et al.

* The CORE-MATH project https://core-math.gitlabpages.inria.fr/. CORE-MATH
  routines are available under the MIT license on a per-file basis.

The musl libc COPYRIGHT file also includes the following notice relevant to
math portions of the library:

------------------------------------------------------------------------------
Much of the math library code (src/math/* and src/complex/*) is
Copyright © 1993,2004 Sun Microsystems or
Copyright © 2003-2011 David Schultz or
Copyright © 2003-2009 Steven G. Kargl or
Copyright © 2003-2009 Bruce D. Evans or
Copyright © 2008 Stephen L. Moshier or
Copyright © 2017-2018 Arm Limited
and labelled as such in comments in the individual source files. All
have been licensed under extremely permissive terms.
------------------------------------------------------------------------------

Copyright notices are retained in src/* files where relevant.
```
