# Data sources

BeamNG.Earth builds the world around you from open data that the BeamNG.Earth server (the program the app starts
on your PC) downloads as you drive. This page explains what each source does, when it is used, and what you see if
it does not answer. Licences and the exact attribution each one asks for are in [CREDITS.md](CREDITS.md).

A few things hold for all of them:

- **Your PC talks to them directly.** There is no BeamNG.Earth middleman server. Requests carry only what the source
  needs to answer (a map tile number, a range of a file, or for search, weather and routing, the place asked about).
  Your e-mail, Steam name or any account details are never sent.
- **Everything is kept on disk** in the cache folder (Settings: the cache folder). A place you have visited loads
  from there the next time, and it keeps working offline.
- **Each source has its own speed limit and back-off.** If one stops answering, the server waits and tries again
  later instead of hammering it. While a source is down, the status line at the top of the screen names it and
  says what it affects, for example:
  `Server OK, some internet data sources not answering: imagery.nationalmap.gov unreachable (detailed US aerial
  photos (NAIP); coarser photos meanwhile)`.
- **Optional sources are not named in the status line.** The world builds without them (weather, search, routing,
  updates, regional photo services with a worldwide fallback, the extra road and railway details), so a source
  blocked in your country does not leave a warning on screen for good.

## Map data: roads, buildings, water, land use

On a network with no IPv4 route (IPv6-only, no NAT64), the public AWS S3 sources below switch to their regional
dual-stack endpoint (`s3.dualstack.<region>.amazonaws.com`, IPv4 and IPv6) after the first IPv4 connection finds no
route; everywhere else they are used as listed. The source names remain the identities for download budgets, status,
cached files and `NO_PROXY`. Signed URLs, requests with an Authorization header and proxied requests keep their
original endpoint. Other providers still need their own IPv6 support.
For the OpenStreetMap keys read by the server and weekly data builders, see the
[OSM tag inventory](docs/OSM_TAGS.md) and [Taginfo project file](docs/taginfo.json).

| Source | Address | What it builds | If it does not answer | Status line |
|---|---|---|---|---|
| Overture Maps (map data releases) | `overturemaps-us-west-2.s3.us-west-2.amazonaws.com` | Every road and railway line, every building (footprint, height, roof shape where mapped), water areas, rivers, land use (parks, farmland, industrial areas), bridges and tunnels as mapped, gas stations, airports' surroundings, and the town, state and country names in the status bar. Read in small ranges of large files: only the part around you. | Places you have not visited before come without roads, buildings or water (and the status bar without the town name) until it answers. Places you have visited load from disk. | named |
| Overture Maps (second copy, on Azure) | `overturemapswestus2.blob.core.windows.net` | The same data, used when the first copy does not answer. | Only matters while the first copy is down too. | named |
| Overture Maps vector tiles (its own tile CDN) | `tiles.overturemaps.org` | The roads, railways, buildings and places of a place not visited before, fast: one small read per area, the same data as the map data releases. | The map data releases above stand in (a few seconds slower for a new place). | named |
| Overture Maps vector tiles (the bucket behind the CDN) | `overturemaps-extras-us-west-2.s3.us-west-2.amazonaws.com`, `overturemaps-extras-us-west-2.s3.amazonaws.com` | The same tiles, used when the CDN is slower or does not answer. | Only matters while the CDN is down too. | named |
| Overture Maps file index | `stac.overturemaps.org` | The list of which file holds which part of the world. | The app carries its own copy of the list, which is used instead. | named |
| OpenStreetMap road details (OSM US Layercake) | `data.openstreetmap.us` | OpenStreetMap's own road tags matched to the roads: lanes, widths, sidewalks, surfaces, speed limits, roads under construction. | Roads keep their width, lane and sidewalk estimates from their class and the land around them. | optional |
| NVDB type 99, Vegoppmerking (Statens vegvesen, NLOD) | `nvdbapiles.atlas.vegvesen.no` | Measured centre and edge markings for supported two-way paved roads in Norway, including tunnels. Set `BNE_NVDB_MARKINGS=on` to opt in. | The usual generated markings remain wherever matching is inconclusive or data is missing. | optional |
| NVDB Skiltplate, type 96 (Statens vegvesen) | `nvdbapiles.atlas.vegvesen.no` | Surveyed place-name and tunnel-name signs in Norway, opt-in with `BNE_NVDB_SIGNS=on` and direction signs enabled. | Stock road signs. | optional |

The marking source is fetched through `netfetch` by map cell using NVDB API v4
`/vegobjekter/api/v4/vegobjekter/99`. The query requests geometry and properties
in EPSG:4326 and follows the API's `start` cursor on the same endpoint. Responses
are kept in the map cache for 14 days. This feature ships zero source data files,
so there are no bundled-data SHA-256 entries. [NVDB data terms](https://www.nvdb.no/rammer-regelverk/vilkar-og-ansvar/vilkar-for-bruk-av-data/)

For Norwegian name signs, the server asks the official [NVDB read API](https://nvdb-docs.atlas.vegvesen.no/nvdbapil/v4/introduksjon/Oversikt/)
for type 96 by a zoom-15 bounding box through `netfetch`. The filter selects plain place-name signs (727.1) and
tunnel-name signs (727.4). It requests EPSG:4326 and includes metadata, properties, geometry and road location,
then follows the response's `metadata.neste.start` cursor at the same endpoint. Complete cells are cached for
14 days. The live source is licensed under [NLOD 2.0](https://data.norge.no/nlod/no/2.0). The feature ships
zero NVDB sign data files, so there are no bundled data SHA-256 values. [NVDB data terms](https://www.nvdb.no/rammer-regelverk/vilkar-og-ansvar/vilkar-for-bruk-av-data/)

## Terrain heights (elevation)

| Source | Address | What it builds | If it does not answer | Status line |
|---|---|---|---|---|
| Mapterhorn's regional elevation archives ([attribution](https://mapterhorn.com/attribution)), on Source Cooperative's mirror | `data.source.coop` | The detailed heights (zooms 13 and deeper: national lidar, as fine as 1 m in parts of Europe and the US): the same tiles as Mapterhorn's tile server, read straight out of its regional PMTiles archives in a few range reads per place, as Mapterhorn's maintainer asked apps to do. A copy is used only once it is proven to be the release Mapterhorn's file list names (its fingerprint is the list's checksum, or the project's checked list of copies says so); otherwise the tile server below is used. | Mapterhorn's own download host below. | named |
| Mapterhorn's regional elevation archives, and its coverage list | `download.mapterhorn.com` | The same archives (the second source), and the list of which areas have detailed heights (so the server does not ask for tiles that do not exist; fetched about once a week). | Mapterhorn's tile server (detailed heights); without the list, new places may load a little slower. | named |
| Mapterhorn terrain tiles | `tiles.mapterhorn.com` | The shape of the ground everywhere: hills, valleys, road cuttings. Mapterhorn combines the best national elevation data with global data elsewhere. Now only the last resort for the detailed zooms (when neither archive host can be read; never for downloads ahead of need), and for the coarse zooms while the project's tile host below is off. | New places use the coarser backup below. | named |
| Mapterhorn terrain tiles, zooms 0-12, on BeamNG.Earth's own tile host | `tiles.tgforever.net` | The same tiles as above for the coarser zooms (the distant terrain, and the ground every deeper zoom starts from), repacked from Mapterhorn's planet archive into packs of 64 tiles a request (Cloudflare R2). Only while the project's switch file (cdn.json in BeamNG.Earth-data) turns it on; the deeper zooms come from Mapterhorn's archives above. | Mapterhorn's own tile server, as before. | named |
| AWS Terrain Tiles (backup) | `s3.amazonaws.com` | Coarser heights (SRTM and similar) where Mapterhorn has none or does not answer. | Only matters while Mapterhorn is down too; with both down, new places have no terrain. | named |
| Copernicus DEM GLO-30 | `copernicus-dem-30m.s3.amazonaws.com` | Heights near the North and South Poles, where the other sources stop. | No terrain past about 85° north or south. | named |
| NRCan HRDEM mosaic (CanElevation) | `canelevation-dem.s3.ca-central-1.amazonaws.com` | Canada's lidar ground heights: the distant terrain is lined up with them (and, opt-in, the near terrain read from them). | Canada's distant terrain may stand on the forest tops. | optional |
| BeamNG.Earth's own lidar road heights (from the USGS 3DEP point clouds, public domain) | `tiles.tgforever.net` | In the US, the bridge deck and approach heights from the 3DEP lidar (the next row), measured once by the project's builder for popular places: a few small files per place instead of the point clouds. Only while the project's switch file (cdn.json in BeamNG.Earth-data) turns it on, and only where they were measured along the same map lines and on the same ground heights as yours. | The point clouds below, as before. | named |
| USGS 3DEP lidar point clouds | `s3-us-west-2.amazonaws.com` | In the US, the real height of bridge decks, measured along each bridge from the lidar points (about 13 MB per map cell full of bridges, once). Off with `BNE_LIDAR_DECKS=off`. | Bridge decks get the estimated heights. | optional |
| NVDB (Statens vegvesen) | `nvdbapiles.atlas.vegvesen.no` | In Norway, the measured heights of bridges and tunnels (and roads where the terrain is coarse). Off with `BNE_ROADZ=off`. | Estimated heights. | optional |
| NVDB paved widths, types 838 and 583 (Statens vegvesen, NLOD) | `nvdbapiles.atlas.vegvesen.no` | With `BNE_NVDB_WIDTHS=on`, the paved width of eligible roads, bridges and tunnels in Norway when no mapped width exists and the survey covers the full road feature. Type 583 fills gaps in type 838. | The usual road specifications supply the width. | optional |
| swissTLM3D (swisstopo) | `BNGE_ROADZ_TLM_URL` (cells cut by `tools/build_swisstlm.py`; none by default) | In Switzerland and Liechtenstein, the measured heights of bridges and tunnels (and roads where the terrain is coarse). Off with `BNE_ROADZ_TLM=off`. | Estimated heights. | optional |
| Hong Kong road network and LiDAR index (CSDI Portal) | `portal.csdi.gov.hk` | In Hong Kong, the Transport Department's road centrelines (which are bridges, at which level, and tunnels) and the index of the CEDD 2020 LiDAR sheets, a few requests per map cell, kept on disk. Off with `BNE_ROADZ_HK=off`. | Estimated heights. | optional |
| Hong Kong LiDAR 2020 (CEDD, CSDI bulk data) | `bulkdata.csdi.gov.hk` | In Hong Kong, the measured heights of bridges (the 0.5 m surface model) and of roads and the near terrain (the 0.5 m terrain model). A 750 x 600 m sheet is a 5-6 MB zip that cannot be read in parts: a dense map cell downloads 15-30 sheets, about 170 MB the first time, kept in a folder capped at 4 GB (`BNE_HK_SHEETS_MB`; one Sha Tin place reads about 240 sheets, 1.3 GB, for its road heights, and with the terrain about 100 sheets, 0.5 GB, more) for the neighbouring cells. The downloads run in the background: a place's heights stay estimated, and its terrain Mapterhorn's, until its sheets are on disk, then measured from the next visit. Off with `BNE_ROADZ_HK=off` (road heights) and `BNE_HKDTM=off` (terrain). | Estimated heights; Mapterhorn's terrain. | optional |
| Hong Kong street lamps (Highways Department, CSDI Portal) | `portal.csdi.gov.hk` | In Hong Kong, the places of the department's lamp posts (one request per map cell and 2000 points, about 150 KB a cell, once; kept as 4-47 KB), drawn as mapped street lamps. Off with `BNE_HK_LAMPS=off`. | Street lamps are guessed along the roads, as everywhere else. | optional |
| 3DBAG (TU Delft 3D geoinformation, 3DGI) | `api.3dbag.nl` | In the Netherlands, each building's measured roof shape, heights and ridge direction (the WFS layer BAG3D:lod22, a request per 250 m square, kept on disk). Off with `BNE_3DBAG=off`. | Predicted roofs. | optional |
| IGN BD TOPO roads | `data.geopf.fr` (WFS) | In France, the measured heights of bridges and tunnels (and roads where the terrain is coarse). Off with `BNE_ROADZ=off`. | Estimated heights. | optional |
| IGN BD TOPO buildings | `data.geopf.fr` (WFS) | In France, the measured height, roof rise, storeys, wall and roof materials and use of each building, joined to the map's outlines, and the buildings the map lacks (about 0.1-0.6 MB per map cell, once; kept as ~20-100 KB). Off with `BNE_BDTOPO=off` (the added buildings alone: `BNE_BDTOPO_EXTRA=off`). | Heights, roofs and materials are predicted, as everywhere else. | optional |
| IGN BD TOPO hedgerows | `data.geopf.fr` (WFS) | In France, the mapped hedges and windbreaks (one request per map cell, once, about 1-20 KB). Off with `BNE_BDTOPO_HAIE=off`. | Hedges only where the tree height map shows them. | optional |
| IGN farm field register (RPG 2024) | `data.geopf.fr` (WFS) | In France, the vineyards, olive groves and orchards the map lacks (one request per map cell, once, about 1-20 KB). Off with `BNE_RPG=off`. | Only the fields the map has. | optional |
| Hong Kong buildings (Lands Department, CSDI Portal) | `portal.csdi.gov.hk` | In Hong Kong, the height above the ground and storeys of each building part, joined to the map's outlines (one to four requests per map cell, up to 0.8 MB, once; kept as up to ~100 KB). Off with `BNE_HK_BUILDINGS=off`. | Heights are predicted, as everywhere else. | optional |
| LidarBC (Province of British Columbia) | `nrs.objectstore.gov.bc.ca` | British Columbia's 10-15 cm aerial photos (around Vancouver and Victoria); opt-in, its lidar terrain and measured tree heights. | Those places get the next photo source. | optional |
| LINZ aerial photos (Land Information New Zealand) | `nz-imagery.s3-ap-southeast-2.amazonaws.com` | Only in New Zealand with Settings > Ground on aerial photos: LINZ's 4-50 cm aerial photos as the ground picture (`BNE_NZORTHO=0` turns them off; read in parts from LINZ's open bucket, kept on your disk; about 2 to 3 MB a square km). An area saved before this source joined does not download them ahead. | Those places get the satellite picture. | optional |

The bundled z12 class map for Mapterhorn `0.0.13` was built in index-only mode from Mapterhorn's coverage index
downloaded on 2026-11-30. The index SHA-256 is `b21777a5dd56af562fae1bc9fc965dd87f8b9aea081f16ee92e8849ea4163061`.
The download ETag is unavailable. The bundled `class12.bin` SHA-256 is
`13d9af370da8bbb0fa800ef391134166e7c4c110f22cdfce0b975c1360c498a1`. [Class map provenance](server/data/class12.NOTICE.md)

## Aerial and satellite photos (what the ground looks like)

The ground's texture comes from the best photo available at each spot, in this order: a regional service, the US
national photos, then worldwide satellite photos. If one does not answer, the next one fills in.

| Source | Address | Where | If it does not answer | Status line |
|---|---|---|---|---|
| BeamNG.Earth's own 1 m aerial photo packs (USDA NAIP, public domain; open national orthophotos) | `tiles.tgforever.net` | Metro areas and main road corridors (prebaked), and places other players drove before (built once by the project's server, then kept): ~1 m per pixel near you and the nearer distant land, one request per ~2 km. Only while the project's switch file (cdn.json in BeamNG.Earth-data) turns it on. A place not built yet asks the project's server (`earth.tgforever.net`) to build its ~15 km square: only the square's number is sent. | The live sources below, as before. | named |
| Regional aerial photos (state and national mapping agencies) | see the list below | the regions below, mostly 10-30 cm per pixel | Coarser photos from the next source (US national photos or Sentinel-2). | optional |
| Maryland six-inch photos (MD iMAP) | `mdgeodata.md.gov` | Maryland, 15 cm per pixel | Coarser photos meanwhile. | named |
| USGS / USDA NAIP aerial photos (Map services and data available from U.S. Geological Survey, National Geospatial Program) | `imagery.nationalmap.gov` | the lower 48 US states, 30-60 cm per pixel, near you | Coarser photos meanwhile. | named |
| USDA NAIP aerial photos (second source) | `apps.geo.fpac.usda.gov` | the same photos, from the US Department of Agriculture | Coarser photos meanwhile. | named |
| USGS The National Map photos (Map services and data available from U.S. Geological Survey, National Geospatial Program) | `basemap.nationalmap.gov` | the US, the middle distance and the distant land | Sentinel-2 satellite photos meanwhile. | named |
| BeamNG.Earth's own tile host (Sentinel-2, ESA WorldCover 2021 composite, CC BY 4.0) | `tiles.tgforever.net` | the whole land to ~20 m per pixel (zoom 13): the distant land, and enlarged the near ground outside the US and the regions above; the 3D map's globe; the world map. Packs of 64 tiles a request (Cloudflare R2). Only while the project's switch file (cdn.json in BeamNG.Earth-data) turns it on. | EOX's 2016 mosaic below, as before. | named |
| Sentinel-2 cloudless 2016 (EOX, CC BY 4.0) | `tiles.maps.eox.at` | the whole world, 10 m per pixel: the open sea, the ice past the packs, and everything when the tile host is off. Also the world map's base layers (Terrain Light, Overlay). EOX's 2018+ mosaics are CC BY-NC-SA and not used (the 2023 one was, until 2026-11-23). | New ground outside the regions above may stay plain (the land cover's colours). | named |

Regional services, each used only inside its own area:
Connecticut (`cteco.uconn.edu`), Massachusetts (`tiles.arcgis.com`), Washington DC (`imagery.dcgis.dc.gov`),
Indiana (`di-ingov.img.arcgis.com`), Ohio (`maps.ohio.gov`), North Carolina (`services.nconemap.gov`),
Pennsylvania (`imagery.pasda.psu.edu`), Virginia (`vginmaps.vdem.virginia.gov`), New York State
(`orthos.its.ny.gov`), New Jersey (`maps.nj.gov`), Delaware (`imagery.firstmap.delaware.gov`), Vermont
(`maps.vcgi.vermont.gov`), Switzerland (`wmts.geo.admin.ch`), France (`data.geopf.fr`), Portugal (`cartografia.dgterritorio.gov.pt`), Spain
(`tms-pnoa-ma.idee.es`), the Netherlands (`service.pdok.nl`), Luxembourg (`wmts1.geoportail.lu`), Austria
(`maps.wien.gv.at`), South Tyrol (`geoservices.buergernetz.bz.it`), Italy (`wms.pcn.minambiente.it`), Poland
(`mapy.geoportal.gov.pl`), Czechia (`ags.cuzk.gov.cz`), Estonia (`tiles.maaamet.ee`), Flanders
(`geo.api.vlaanderen.be`), Bavaria (`geoservices.bayern.de`), North Rhine-Westphalia (`www.wms.nrw.de`),
Baden-Wurttemberg (`owsproxy.lgl-bw.de`), Lower Saxony (`opendata.lgln.niedersachsen.de`), Berlin
(`gdi.berlin.de`), Hesse (`www.gds-srv.hessen.de`), Hamburg (`geodienste.hamburg.de`), Bremen
(`geodienste.bremen.de`), Schleswig-Holstein (`dienste.gdi-sh.de`), Mecklenburg-Vorpommern (`www.geodaten-mv.de`),
Brandenburg (`isk.geobasis-bb.de`), Saxony-Anhalt (`www.geodatenportal.sachsen-anhalt.de`), Saxony
(`geodienste.sachsen.de`), Thuringia (`www.geoproxy.geoportal-th.de`), Saarland (`geoportal.saarland.de`),
Rhineland-Palatinate (`geo4.service24.rlp.de`), Japan (`cyberjapandata.gsi.go.jp`), Hong Kong
(`mapapi.hkmapservice.gov.hk`), New South Wales (`maps.six.nsw.gov.au`), Tasmania
(`services.thelist.tas.gov.au`) and Ontario (`ws.geoservices.lrc.gov.on.ca`).

## Land cover, trees and water

| Source | Address | What it builds | If it does not answer | Status line |
|---|---|---|---|---|
| ESA WorldCover (10 m land cover) | `esa-worldcover.s3.eu-central-1.amazonaws.com` | What covers the ground: forest, grass, fields, bare rock, sand, built-up land. It picks the ground materials (and their grip), rocks, which streets count as town streets, and the sounds of the landscape. | Places not visited before get a plain default ground until it answers; they are painted again once it does. | named |
| Meta / WRI canopy heights | `dataforgood-fb-data.s3.amazonaws.com` | The trees: where each one stands and how tall it is, from a map of tree heights metre by metre (forests, gaps, clearings, street trees). | Places not visited before have no trees until it answers. | named |
| SR16 dominant tree groups, NIBIO | `https://wms.nibio.no/cgi-bin/sr16`, layer `SRVTRESLAG` | With `BNE_SR16=on`, canopy vegetation in mainland Norway uses the mapped spruce, pine and broadleaf stands to choose stock tree models. | The normal vegetation rules supply tree groups. | optional |
| NOAA NCEI bathymetry | `gis.ngdc.noaa.gov` | The depth of the sea along coasts (down to about 3 m detail along US coasts): the sea floor you can drive or sink into. | New coasts get a plain, evenly sloping sea floor. | named |

The SR16 fetch uses WMS 1.3.0 `GetMap` with `CRS=EPSG:3857`, a map cell's bounds and a 256 × 256
transparent PNG. The server requests these on demand through `netfetch` and caches them locally under
`mapdata/sr16-wms-v1-<half-year>/`, reading them again each half-year. The [published legend](https://register.geonorge.no/data/documents/tegneregler_sr16_v2_presentasjonsregler-nibio-sr16-20220128_.pdf)
defines the three solid colours the native kernel reads. Mixed stands and cells without coverage
keep the existing tree groups. The project uses its existing Overture country index to check the
cell and tree locations. No SR16 data is bundled.

## Railways, airports and other details

| Source | Address | What it builds | If it does not answer | Status line |
|---|---|---|---|---|
| OpenStreetMap wind turbines, distributed by GMWID / Geomermaids | Bundled index; no gameplay requests | Mapped individual turbines worldwide, with installed stock animated shapes. OSM snapshot 2026-10-31; source, license and refresh details in `server/wind_turbines.provenance.json`. | Gameplay uses the bundled copy offline. If the index is missing or damaged, only the verified Happy Jack fallback remains and the server logs a warning. | no runtime host |
| OpenStreetMap shop entrances and signs on posts, through QLever | Bundled index; no gameplay requests | Which side of a shop its door is on, and where a chain's sign stands on its own post, for the experimental Storefronts (off by default). The date of the map data was not recorded; details in `server/data/storefront_index.NOTICE.md`. | Without it, doors go to the street side and there are no signs on posts. | no runtime host |
| BeamNG.Earth's weekly data (GitHub Pages) | `tecnagamer.github.io` (the lists), `tiles.tgforever.net` (the files; Pages when it fails) | Built every week from the whole OpenStreetMap planet by this project: railway details (track gauge, electrification, disused and abandoned lines, level crossings and their barriers) and, in the US, the Federal Railroad Administration's list of the gates, lights and crossbucks at each level crossing. | Railways keep their basic class; level crossings get equipment by road size. | optional |
| Measured roofs (GitHub Pages) | `tecnagamer.github.io` (the lists), `tiles.tgforever.net` (the files; Pages when it fails) | The shape and height of each building in Germany (the states' LoD2 models), Switzerland and Liechtenstein (swissBUILDINGS3D) Estonia (the Land and Spatial Development Board's LoD2 models) and Vienna (the city's roof model), reduced by this project to a small file per ~25 km and country. Fetched once per area, in those countries only. | The roofs are predicted, as everywhere else. | named |
| New York's measured building massing (GitHub Pages) | `tecnagamer.github.io` (the lists), `tiles.tgforever.net` (the files; Pages when it fails) | In New York City, the setbacks of the city's taller buildings (each roof level a part: podiums, towers, bulkheads), from the city's 2014 3-D Building Model checked against its live Building Footprints, reduced by this project to a small file per map cell (~2 km). Fetched once per area, in New York City only. Off with `BNE_NYC_MASSING=off`. | Buildings keep the map's outline and height. | optional |
| New York's rooftop water tanks (GitHub Pages) | `tecnagamer.github.io` (the lists), `tiles.tgforever.net` (the files; Pages when it fails) | In New York City, where the rooftop water tanks are: points found by this project on the state's 2024 aerial photo, a small file per map cell (~2 km). Fetched once per area, in New York City only, and only once published. Off with `BNE_NYC_TANKS=off`. | The tanks are placed by a rule (a share of the mid-rise flat roofs). | optional |
| OurAirports | `davidmegginson.github.io` | Airports and their runways (position, length, width, surface), for paved runways and levelled airfields. Fetched about once a week. | The copy on disk is used. | named |
| 3D Model Repository | `3dmr.eu` | 3D models of landmarks (the Eiffel Tower, the Dragon Bridge in Da Nang, ...) where the map links one: the models near you are looked up and downloaded once, then kept in the cache. Off on the settings page ("3D models from 3dmr.eu"). | The usual buildings and bridges stay there; asked again on a later visit. | optional |
| OpenStreetMap API | `api.openstreetmap.org` | The outline of the building a 3dmr.eu model stands on, read once per model to turn the model the way the building faces. Only with `BNE_OSM_API_SIGNS=1` (off by default): mapped state welcome boards' tags and posted park exits, in small batches cached for a week. | The model is placed as downloaded. | optional |

## Live services (used only when you use the feature)

| Source | Address | What it does | What is sent | If it does not answer | Status line |
|---|---|---|---|---|---|
| NASA GIBS (VIIRS true colour) | `gibs.earthdata.nasa.gov` | The clouds you see from space: the latest satellite day round the point under you, only while the camera is far above the clouds. | Which map tiles round your position (no other data). | No clouds from orbit until it answers. | optional |
| Open-Meteo | `api.open-meteo.com` | Real weather (clouds, rain, snow, wind, fog) and the local time zone. The daily budgets are our own politeness caps. | The position you are at. | The weather stays as it is. | optional |
| NOAA IMS snow cover (NSIDC) | `noaadata.apps.nsidc.org` | The satellites' daily 1 km snow map of the Northern Hemisphere, for where snow lies (Experimental "Local snow" only): one file a day, kept for three days. The daily budgets are our own politeness caps. | Nothing but the day's file name. | The snow comes from the weather alone. | optional |
| Photon (komoot) | `photon.komoot.io` | The map's address and place search. (The status bar's town names no longer come from it: they are read from the Overture Maps data.) | What you type, and your position (to rank nearby results first). | Search says it is unavailable for a moment. | optional |
| Nominatim (OpenStreetMap) | `nominatim.openstreetmap.org` | The map's street and address search, only when you press Enter (its usage policy forbids autocomplete). What you typed is sent to it, with an area around your position as a bias. |
| Place photos for add-ons (Wikimedia Commons, Mapillary) | `commons.wikimedia.org`, `upload.wikimedia.org`, `thumb.wikimedia.org`, `graph.mapillary.com`, Mapillary's image CDN (`*.fbcdn.net`, `*.mapillary.com`) | Only once the player turns on Settings > Interface > Photos of places for add-ons (off by default), and then only when an add-on asks (`api.placePhotos`, modding API 1.16) for places it shows: the place's position goes to Commons (its name is not sent: it is compared with the photos' titles on your computer), and to Mapillary (only with the player's own Mapillary token, sent to Mapillary in a header and kept nowhere). The photos keep their photographers' free licences (CC BY-SA on Mapillary; CC BY, CC BY-SA, CC0 or public domain on Commons) and each comes with its credit and link for the add-on to show. |
| Wikipedia, Wikidata | `en.wikipedia.org`, `de.wikipedia.org`, `fr.wikipedia.org`, `it.wikipedia.org`, `es.wikipedia.org`, `pt.wikipedia.org`, `nl.wikipedia.org`, `pl.wikipedia.org`, `cs.wikipedia.org`, `sk.wikipedia.org`, `sv.wikipedia.org`, `no.wikipedia.org`, `da.wikipedia.org`, `fi.wikipedia.org`, `hu.wikipedia.org`, `ro.wikipedia.org`, `el.wikipedia.org`, `tr.wikipedia.org`, `ru.wikipedia.org`, `uk.wikipedia.org`, `ja.wikipedia.org`, `ko.wikipedia.org`, `zh.wikipedia.org`, `hr.wikipedia.org`, `sl.wikipedia.org`, `bg.wikipedia.org`, `sr.wikipedia.org`, `www.wikidata.org` | Landmarks in the map's search as you type (what you typed is sent; not your position). The answers to "highest bridge in Switzerland" ship with the app (`server/superlatives_data.py`, from Wikidata, CC0). |
| OSRM routing (FOSSGIS) | `routing.openstreetmap.de` | GPS routes over long distances on the map. | The start and the destination of the route. | No new route until it answers. | optional |
| Valhalla routing (FOSSGIS) | `valhalla1.openstreetmap.de` | GPS routes without highways, when "Avoid highways" is on, and the route of a bus line you drive (Bus lines). | The start and the destination of the route, and the heading. | The normal route instead. | optional |
| LINZ Data Service (Land Information New Zealand) | `data.linz.govt.nz` | New Zealand's farm fences and shelter belts, from the Topo50 map layers (a 0.05 degree block at a time, kept on your disk). Only when you have set up your own free LINZ key (LINZ_API_KEY, or linz_api_key.txt in ~/.config/beamng-earth/, or beside the repository's folder when run from source). A refused key switches it off until the next start. | The block's corners and your key (a secret: never logged or stored in the cache; no redirect is followed). | No fences or belts from it; the rest of the world is as before. | optional |
| adsb.lol | `api.adsb.lol` | Live air traffic (off by default; Settings, Air traffic): the aircraft around you, about every 15 seconds while it is on and you are in the world. Aircraft data © adsb.lol contributors (ODbL). | Your approximate area only: a point on a 0.25 degree grid (about 17 miles / 28 km), never your exact position, and a search radius. | The aircraft stay where they are predicted; airplanes.live or adsb.fi stand in. | optional |
| airplanes.live, adsb.fi | `api.airplanes.live`, `opendata.adsb.fi` | Stand-ins for live air traffic, asked only while adsb.lol is slow, refusing or rate-limiting ([adsb.fi](https://adsb.fi) asks for this credit with a link). | The same coarse point and radius. | No new aircraft until a source answers. | optional |
| adsbdb | `api.adsbdb.com` | Where each airline flight is going, only with Flight routes on; kept in memory only, never saved. | The flight numbers of the aircraft around you (not your position). | No routes in the labels. | optional |
| EGM2008 gravity model (SourceForge) | `downloads.sourceforge.net` | Real gravity, which differs slightly from place to place (74 MB, downloaded once). | Nothing but the download. | Standard gravity is used. | optional |

## Earth Radio

| Source | Address | Use |
|---|---|---|
| Radio Browser and Wikidata | `*.api.radio-browser.info`, `query.wikidata.org` | Radio Browser receives a search centre rounded to one degree, or a country code. Wikidata receives a centre rounded to half a degree for nearby station records. |
| FCC | `transition.fcc.gov`, `www.fcc.gov` | Upstream US AM and FM transmitter records. During play the server reads the project's weekly FCC pack from GitHub Pages. It can use an older verified pack when a shard is unavailable. |
| Icecast | `dir.xiph.org` | Stream directory for matching stations to playable audio. |
| National Weather Service | `www.weather.gov`, `api.weather.gov` | The weather-band catalogue uses the NOAA transmitter list from the website. The API policy covers forecasts and alerts. |
| Radio Garden and iHeart | `radio.garden`, `us.api.iheart.com` | Optional station directories. Radio Garden supplies channels by place. iHeart supplies a US station list. |
| TuneIn and StreamTheWorld | `opml.radiotime.com`, `playerservices.streamtheworld.com` | Optional stream lookups. TuneIn receives town or country searches. StreamTheWorld receives station mount names. |

## The app itself

| Source | Address | What it does | If it does not answer | Status line |
|---|---|---|---|---|
| GitHub (update check) | `raw.githubusercontent.com` | Checks a few times a day whether a newer version is out. | No update notice. | optional |
| GitHub (one-click update) | `api.github.com`, `github.com` | Downloads the new version when you press the update button. | The update waits. | optional |
| BeamNG.Earth server list | `earth.tgforever.net` | The BeamNG.Earth tab in BeamMP's server browser, when you open it or press Refresh. | The list stays empty. | optional |

## Data that comes with the app (no download)

- **Country and state borders, big town names** (Natural Earth): the world map.
- **US Interstates and US routes** (Natural Earth): the world map's Highways layer.
- **Spain's provinces** (IGN's administrative limits through es-atlas, simplified to ~200 m; `server/data/es_provinces.json`):
  which regional building style a place in Spain takes (`BNE_ES_HOUSES=on`).
- **Climate zones** (Beck et al. Köppen-Geiger map): which trees grow where and which landscape sounds play.
- **Ecoregions, forest leaf types, European tree genera** (RESOLVE Ecoregions 2017; Copernicus Global Land Cover
  100 m, 2019; ForestPaths European Tree Genus Map 2020, early access). The trees' species are chosen by
  them (`server/vegetation.py`, `native/earthfast/src/species.rs`).

  **Rebuilding the species maps.** Each file is made by one script from its public source. Vegetation cells include
  a digest of all of them in their cache key (`vegetation.data_key`). If a rebuilt file's hash differs, compare the decoded arrays.
  PNG and npz encoders can differ between Pillow and numpy versions.

  | File | sha256 | Recipe |
  |---|---|---|
  | `server/ecoregions_2017_0p05.png` | `a6fba5c0fc2cb1149c7777d7083be3beef6180f300ebc4ea3a18b387adf98a31` | `Ecoregions2017.zip` from https://storage.googleapis.com/teow2016/, unzipped; `python tools/build_ecoregions.py Ecoregions2017.shp` (pyshp, Pillow) |
  | `server/ecoregions_2017.json` | `83513689e262e11e273f557e224e26c544d97aeab14f300155e784a89d084c01` | written by the same run |
  | `server/leaftype_2019.png` | `ef16c485d6f6bfd4c919d28b5b9ce99ed05950769e98296ecd9c89c756ceaa0e` | `PROBAV_LC100_global_v3.0.1_2019-nrt_Forest-Type-layer_EPSG-4326.tif` from Zenodo record 3939050; `python tools/build_leaftype.py <that tif>` (tifffile, imagecodecs) |
  | `server/treegenus_2020.npz` | `c757e759d2fa32f0eae7386e4b67758e225fb998784d2c2b748872889835b403` | the tiles of Zenodo record 13341104 (`ulx_*.zip`) in one folder; `python tools/build_treegenus.py <folder>` (overview level 2, 40 m; tifffile, imagecodecs) |
  | `server/leaftype_cci_2015.png` | (none) | not built or shipped yet: `ESACCI-LC-L4-LCCS-Map-300m-P1Y-2015-v2.0.7.tif` from CEDA (https://dap.ceda.ac.uk/neodc/esacci/land_cover/data/land_cover_maps/v2.0.7/); `python tools/build_leaftype_cci.py <that tif>` (tifffile; imagecodecs if compressed). Once built it needs a sha256 here, a `tools/build_app.py` line and `leaftype.PATHS` |
- **Oil wells and refineries** (OpenStreetMap, exported once): pump jacks, refinery sounds.
- **Power plants** (OpenStreetMap through GMWID, WRI's Global Power Plant Database, Global Energy Monitor,
  GeoNuclearData, powerplantmatching; bundled, no requests while playing): the map's Power plants layer, the plants'
  steam plumes and lights, the real cooling towers and chimneys.
- **Bridge types** (the US National Bridge Inventory and Wikidata): trusses, arches, suspension and cable-stayed
  bridges, and their real spans and heights.
- **The Overture Maps file index**: a copy for when its server does not answer.
- **Speed cameras in Russia** (OpenStreetMap `highway=speed_camera`, exported once on 2026-11-29 with
  the query of the maintainer tool `tools/update_cameras.py`; ODbL): traffic driver styles, when switched on, slow traffic down for them. Read offline:
  nothing is requested while playing.
- **Interstate mile references** (`server/mile_markers_us.json`): the restored Michigan DOT and Kentucky
  Transportation Cabinet inventory from the 1.7.0 custom build, dated 2026-10-23. Source URLs and calibration
  metadata are included in the file. These supplement the weekly OSM sign shards.
- **Kentucky I-65/I-75 and southern Indiana I-65 corridors** (`server/ky_interstate_medians.json`):
  OpenStreetMap contributors (ODbL), Kentucky Transportation Cabinet and Indiana DOT reference posts.
  The file retains the source credits, snapshot hashes and calibrated 0.2-mile stations. It identifies
  the custom median treatments; placement uses the currently generated pavement.

## Never contacted

The server never asks OSM's vector tiles or Protomaps at runtime. Overpass is used only for category searches
and for the bus lines the player asks for, never for terrain streaming or bulk downloads.

## Bus lines on request

`overpass-api.de` supplies the bus and trolleybus routes (OpenStreetMap contributors, ODbL) with a stop near the player when
they press **Find lines here** in the Bus lines window: one request, never while driving, ahead of need or by itself. The position is
rounded to 0.005 degrees (about a third of a mile). The query finds the nearby stops first, then their routes, and asks for no road
geometry (25-second and 16 MiB limits on the server). Its own policy (`overpass-api.de#bus`): one request at a time, one per 30 seconds,
20/day soft budget (30 hard), 4-second connection and 30-second read timeout, 16 MiB answer limit, no retry, no second server.
Answers are kept for 30 days in the download cache (`buslines/`); when Overpass or the network is down, the lines of an earlier
lookup nearby are shown instead.

## Category search on Enter

`overpass-api.de` supplies named OSM category matches within 15 km for line/area categories and 50 km for peaks, race tracks, airports and dams.
Small named regions are restricted by both the category radius and their bounds. Each query has a
5-second query timeout (4-second HTTP timeout), an 8 MiB memory budget, and returns at most 200 centers and tags. This is a bounded sample,
not an exhaustive nearest-neighbor database. `query.wikidata.org` supplies up to 24 notable instances of
reviewed class families (P31/P279*), ordered by Wikipedia sitelinks (at least 20). Both use the project's descriptive User-Agent,
one concurrent request, at most one request per 10 seconds and 100/day/host, no automatic retries or prefetch.
Answers, including empty answers, are cached in memory for an hour. Re-asks share in-flight work; admission failures (rate limit, budget, open breaker) cool down
for at most 10 seconds; other failures for a minute. Named anchors are resolved by Nominatim on Enter, cached and shared across both category sources.
Nominatim remains limited to one request per second with no autocomplete; see its
[usage policy](https://operations.osmfoundation.org/policies/nominatim/).

Nearby named places come first, then up to two notable distant suggestions; duplicates are removed. Strong ordinary
name matches still appear. Distances are great-circle miles from the unrounded player position (or the named origin if no player is known),
recomputed after the candidate cache on every search, not road distances. Country is shown when supplied by
the source; no extra reverse-geocoding requests are made. Broad `in <country/state>` searches use Wikidata within
approximate bounding-box limits only, so border matches may be imperfect. Small `in` regions also query Overpass;
`near` searches use the named location as their origin. Large regions may have few results for sparsely mapped classes.
Rally/gravel, off-road and rock crawling use terrain/sport tag proxies, not verified routes or access guarantees.
OSM object centers and Wikidata coordinates identify the destination, not a verified drivable entrance.

## Optional traffic vehicles

The launcher reads the installed game and optional Agent Traffic ZIP locally to prepare vehicle shapes. See [Hybrid traffic](docs/HYBRID_TRAFFIC.md) and [credits](CREDITS.md).
