"""Regional aerial imagery beyond Maryland (the user, 2026-10-15: "I think only maryland has the high res data. Try to
add the other data sources you found"): keyless state and national orthophoto services with an open or permissive
licence (docs/research/2026-10-10-us-state-imagery.md, docs/research/2026-10-10-imagery-sources-world.md), each
limited to its own bounding box. They come first in imagery.DEFAULT_CHAIN; where one has nothing (outside its state
inside the box: blank tiles) the next source fills in, down to NAIP, USGS and Sentinel-2.

Kinds: XYZ caches ({z}/{x}/{y}; {ty} is the TMS row 2^z - 1 - y), and WMS / ArcGIS export services (export=2: one
1024 px request per z15 parent, split into z17 tiles; lazy: fetched ahead of the player by warm(), as md6in).
"""

WMS = ("SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0&STYLES=&CRS=EPSG:3857&BBOX={bbox}&WIDTH={size}&HEIGHT={size}"
       "&FORMAT=image/jpeg")
ARCGIS_EXPORT = "bbox={bbox}&bboxSR=3857&imageSR=3857&size={size},{size}&format=jpg&f=image"
# a WMS without Web Mercator: the tile's extent in latitude / longitude (imagery.lat_lon_bbox)
WMS_4326 = ("SERVICE=WMS&REQUEST=GetMap&VERSION=1.3.0&STYLES=&CRS=EPSG:4326&BBOX={bbox4326}&WIDTH={size}&HEIGHT={size}"
            "&FORMAT=image/jpeg")
# DGT's MapProxy rejects image/jpeg (its advertised JPEG type is malformed).
# PNG with an opaque white background uses the existing export nodata policy.
DGT_WMS = ("SERVICE=WMS&REQUEST=GetMap&VERSION=1.1.1&STYLES=&SRS=EPSG:3857&BBOX={bbox}&WIDTH={size}&HEIGHT={size}"
           "&FORMAT=image/png&TRANSPARENT=FALSE&BGCOLOR=0xFFFFFF")

# The place each regional source covers, for the player (netfetch.role_of: what a source that does not answer affects)
PLACE = {
    "ct2023": "Connecticut", "ma2025": "Massachusetts", "dc2025": "Washington, DC", "indiana": "Indiana",
    "ohio": "Ohio", "ncarolina": "North Carolina", "penn": "Pennsylvania", "virginia": "Virginia",
    "newyork": "New York State", "newjersey": "New Jersey", "delaware": "Delaware", "vermont": "Vermont",
    "swiss": "Switzerland", "france": "France", "pt_dgt2021": "Portugal", "pt_dgt2018": "Portugal",
    "spain": "Spain", "netherlands": "the Netherlands",
    "luxembourg": "Luxembourg", "austria": "Austria", "it_bolzano": "South Tyrol", "it_pcn": "Italy",
    "poland": "Poland", "czechia": "Czechia", "estonia": "Estonia", "flanders": "Flanders (Belgium)",
    "de_bayern": "Bavaria", "de_nrw": "North Rhine-Westphalia", "de_bw": "Baden-Wurttemberg",
    "de_nds": "Lower Saxony", "de_berlin": "Berlin", "de_hessen": "Hesse", "de_hamburg": "Hamburg",
    "de_bremen": "Bremen", "de_sh": "Schleswig-Holstein", "de_mv": "Mecklenburg-Western Pomerania",
    "de_bb": "Brandenburg", "de_st": "Saxony-Anhalt", "de_sn": "Saxony", "de_th": "Thuringia",
    "de_saarland": "Saarland", "de_rp": "Rhineland-Palatinate", "japan": "Japan",
    "hongkong": "Hong Kong",
    "au_nsw": "New South Wales", "au_tas": "Tasmania", "ontario": "Ontario",
}

# An export source that burns a mark into a corner of every image it serves: px its request reaches past the parent's
# top and left edges, cut off again before the split (imagery.Source.margin). M-V's "(c) GeoBasis-DE/M-V" stands in
# the top-left ~100 x 12 px of every GetMap answer, whatever its size (2026-11-23)
MARGIN = {"de_mv": 24}

# name: (url, attribution, (south, west, north, east), kind, leaf_off)
#   kind "xyz": an XYZ / TMS cache; "export": a WMS / ArcGIS export (lazy)
REGIONAL = {
    # --- United States (state programmes; spring leaf-off flights) ---------------------------------------------
    "ct2023": ("https://cteco.uconn.edu/ctraster/rest/services/images/Ortho_2023_tiled/ImageServer/tile/{z}/{y}/{x}",
               "CT ECO 2023 orthoimagery (CC0)", (40.95, -73.73, 42.06, -71.78), "xyz", True),
    "ma2025": ("https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/Massachusetts_Aerial_Imagery_2025/"
               "MapServer/tile/{z}/{y}/{x}", "MassGIS 2025 aerial imagery", (41.23, -73.51, 42.89, -69.92), "xyz", True),
    "dc2025": ("https://imagery.dcgis.dc.gov/dcgis/rest/services/Ortho/Ortho_2025/ImageServer/exportImage?bandIds=0,1,2&"
               + ARCGIS_EXPORT, "DC OCTO 2025 orthophoto (CC BY 4.0), data changed", (38.79, -77.12, 39.0, -76.91), "export", True),
    "indiana": ("https://di-ingov.img.arcgis.com/arcgis/rest/services/CacheWebMercator/IndianaCurrentImageryCacheL19v4/"
                "MapServer/tile/{z}/{y}/{x}", "Indiana IGIO orthoimagery (CC0)", (37.77, -88.10, 41.77, -84.78), "xyz", True),
    "ohio": ("https://maps.ohio.gov/image/rest/services/osip_3_cache/MapServer/tile/{z}/{y}/{x}",
             "OGRIP OSIP orthoimagery (public domain)", (38.40, -84.82, 42.0, -80.52), "xyz", True),
    "ncarolina": ("https://services.nconemap.gov/secure/rest/services/Imagery/Orthoimagery_Latest_cached/ImageServer/"
                  "tile/{z}/{y}/{x}", "NC OneMap orthoimagery (NC CGIA, NC 911 Board)", (33.84, -84.33, 36.59, -75.45),
                  "xyz", True),
    "penn": ("https://imagery.pasda.psu.edu/arcgis/rest/services/PEMAImagery2021_2023cache/MapServer/tile/{z}/{y}/{x}",
             "PEMA orthoimagery via PASDA", (39.72, -80.52, 42.27, -74.69), "xyz", True),
    "virginia": ("https://vginmaps.vdem.virginia.gov/arcgis/rest/services/VBMP_Imagery/MostRecentImagery_WGS/MapServer/"
                 "tile/{z}/{y}/{x}", "VGIN VBMP imagery", (36.54, -83.68, 39.47, -75.24), "xyz", True),
    "newyork": ("https://orthos.its.ny.gov/arcgis/rest/services/wms/Latest/MapServer/export?" + ARCGIS_EXPORT,
                "NYS ITS GIS Program Office orthoimagery", (40.49, -79.77, 45.02, -71.85), "export", True),
    "newjersey": ("https://maps.nj.gov/arcgis/rest/services/Basemap/Orthos_Natural_2020_NJ_WM/MapServer/tile/{z}/{y}/{x}",
                  "NJ OIT Office of GIS 2020 orthoimagery", (38.92, -75.57, 41.36, -73.89), "xyz", True),
    "delaware": ("https://imagery.firstmap.delaware.gov/imagery/rest/services/DE_Imagery/DE_Imagery_2024/ImageServer/"
                 "tile/{z}/{y}/{x}", "Delaware FirstMap 2024 imagery", (38.45, -75.79, 39.84, -75.04), "xyz", True),
    "vermont": ("https://maps.vcgi.vermont.gov/arcgis/rest/services/EGC_services/IMG_VCGI_CLR_WM_CACHE/ImageServer/"
                "tile/{z}/{y}/{x}", "VCGI orthoimagery", (42.72, -73.44, 45.02, -71.46), "xyz", True),
    # --- Europe -------------------------------------------------------------------------------------------------
    "swiss": ("https://wmts.geo.admin.ch/1.0.0/ch.swisstopo.swissimage/default/current/3857/{z}/{x}/{y}.jpeg",
              "(c) swisstopo SWISSIMAGE", (45.80, 5.95, 47.81, 10.50), "xyz", False),
    "france": ("https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=ORTHOIMAGERY.ORTHOPHOTOS"
               "&STYLE=normal&TILEMATRIXSET=PM&FORMAT=image/jpeg&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}",
               "IGN BD ORTHO (Licence Ouverte 2.0)", (41.30, -5.20, 51.10, 9.60), "xyz", False),
    # Newer northern flights first; blank parts fall through to the mainland 2018
    # coverage. Both services advertise the whole mainland, but the 2021 flights hold
    # imagery only north of ~39.58 N (Braga to Leiria; Santarem, Lisbon, Evora and Faro
    # come back ~97 % white, ~260 ms per empty z15 parent: PR #868's review). 39.5 keeps
    # the south from asking it first. Keep both ahead of Spain, whose broad box also
    # includes Portugal.
    "pt_dgt2021": ("https://cartografia.dgterritorio.gov.pt/ortos2021/service?LAYERS=Ortos2021-RGB&" + DGT_WMS,
                   "DGT Portugal orthophotos 2021 (CC BY 4.0), data changed", (39.50, -10.20, 42.28, -5.95), "export", False),
    "pt_dgt2018": ("https://cartografia.dgterritorio.gov.pt/ortos2018/service?LAYERS=Ortos2018-RGB&" + DGT_WMS,
                   "DGT Portugal orthophotos 2018 (CC BY 4.0), data changed", (36.72, -10.20, 42.28, -5.95), "export", False),
    "spain": ("https://tms-pnoa-ma.idee.es/1.0.0/pnoa-ma/{z}/{x}/{ty}.jpeg", "Obra derivada de PNOA maxima actualidad 2026 CC-BY 4.0 scne.es "
              "((c) IGN Espana), data changed",
              (27.60, -18.20, 43.80, 4.40), "xyz", False),
    "netherlands": ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/EPSG:3857/{z}/{x}/{y}.jpeg",
                    "Beeldmateriaal.nl / PDOK (CC BY 4.0, not verified for this layer), data changed", (50.75, 3.35, 53.56, 7.23), "xyz", True),
    "luxembourg": ("https://wmts1.geoportail.lu/opendata/wmts/ortho_latest/GLOBAL_WEBMERCATOR_4_V3/{z}/{x}/{y}.jpeg",
                   "geoportail.lu orthophoto (CC0)", (49.44, 5.73, 50.19, 6.53), "xyz", False),
    "austria": ("https://maps.wien.gv.at/basemap/bmaporthofoto30cm/normal/google3857/{z}/{y}/{x}.jpeg",
                "Datenquelle: basemap.at (CC BY 4.0), data changed", (46.37, 9.53, 49.02, 17.16), "xyz", False),
    # Italy (the user's reports #40 / #44 at the Stelvio Pass, 2026-10-17: "Ground to blurry here", the 10 m Sentinel
    # mosaic): South Tyrol's 2024 flight (open data, no access constraints) inside its province, then the national
    # 2012 orthophoto (Geoportale Nazionale, both UTM zones' layers; plain http: its https redirects there) for the
    # rest of the country
    "it_bolzano": ("https://geoservices.buergernetz.bz.it/mapproxy/wms?LAYERS=gvcc-Orthoimagery:Aerial-2024-RGB&" + WMS,
                   "Orthophoto 2024 (c) Consorzio dei Comuni della Provincia di Bolzano / "
                   "Suedtiroler Gemeindenverband (CC BY 4.0), data changed", (46.22, 10.38, 47.10, 12.48), "export", False),
    "it_pcn": ("http://wms.pcn.minambiente.it/ogc?map=/ms_ogc/WMS_v1.3/raster/ortofoto_colore_12.map&"
               "LAYERS=OI.ORTOIMMAGINI.2012.32,OI.ORTOIMMAGINI.2012.33&" + WMS,
               "Geoportale Nazionale (MASE) orthophoto 2012, imagery by AGEA (the service states: "
               "AccessConstraints Nessuno), data changed", (35.40, 6.60, 47.10, 18.60), "export", False),
    # Poland (a user's tip, 2026-10-22, from MapNG's developer): GUGiK's national orthophoto (Geoportal, ~25 cm; free
    # to download and use for any purpose, no access constraints in its INSPIRE record); its WMS has no Web Mercator
    "poland": ("https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/HighResolution?LAYERS=Raster&" + WMS_4326,
               "Ortofotomapa (c) GUGiK, geoportal.gov.pl", (49.00, 14.12, 54.84, 24.15), "export", False),
    "czechia": ("https://ags.cuzk.gov.cz/arcgis1/rest/services/ORTOFOTO_WM/MapServer/tile/{z}/{y}/{x}",
                "Ortofoto (c) CUZK, 2026 (CC BY 4.0), data changed (re-encoded for the map; "
                "reprojected and processed for terrain)", (48.55, 12.09, 51.06, 18.86), "xyz", False),
    "estonia": ("https://tiles.maaamet.ee/tm/tms/1.0.0/foto@GMC/{z}/{x}/{ty}.jpg", "Ortofoto: Republic of Estonia Land and "
                "Spatial Development Board (Maa- ja Ruumiamet) 2026 (open data licence, "
                "https://geoportaal.maaruum.ee/opendata-licence), data changed",
                (57.50, 21.70, 59.70, 28.30), "xyz", False),
    "flanders": ("https://geo.api.vlaanderen.be/omw/wms?LAYERS=OMWRGB25VL&" + WMS, "Digitaal Vlaanderen orthophoto",
                 (50.68, 2.54, 51.51, 5.92), "export", True),
    "de_bayern": ("https://geoservices.bayern.de/od/wms/dop/v1/dop20?LAYERS=by_dop20c&" + WMS,
                  "Bayerische Vermessungsverwaltung - www.geodaten.bayern.de, DOP20 (CC BY 4.0), "
                  "data changed", (47.27, 8.97, 50.57, 13.84), "export", False),
    "de_nrw": ("https://www.wms.nrw.de/geobasis/wms_nw_dop?LAYERS=nw_dop_rgb&" + WMS, "Geobasis NRW DOP (dl-de/zero-2-0)",
               (50.32, 5.86, 52.53, 9.46), "export", False),
    "de_bw": ("https://owsproxy.lgl-bw.de/owsproxy/ows/WMS_LGL-BW_ATKIS_DOP_20_C?LAYERS=IMAGES_DOP_20_RGB&" + WMS,
              "Datenquelle: LGL-BW (2026) dl-de/by-2-0, www.lgl-bw.de, DOP20, data changed", (47.53, 7.51, 49.79, 10.50), "export", False),
    # Hamburg and Bremen before Lower Saxony, whose box holds both. Hamburg's time series also carries satellite
    # years under a closed licence (Pleiades 2022, Maxar 2023): its own 2024 flight pinned (TIME=2024)
    "de_hamburg": ("https://geodienste.hamburg.de/wms_dop_zeitreihe_belaubt?LAYERS=dop_zeitreihe_belaubt&TIME=2024&"
                   + WMS, "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung (LGV), DOP 2024 "
                   "(dl-de/by-2-0), data changed", (53.39, 9.73, 53.74, 10.33), "export", False),
    "de_bremen": ("https://geodienste.bremen.de/wms_dop20_2023?LAYERS=DOP20_2023_HB,DOP20_2023_BHV&" + WMS,
                  "Landesamt GeoInformation Bremen DOP20 2023 (CC BY 4.0), data changed", (53.01, 8.48, 53.61, 8.99), "export", True),
    "de_nds": ("https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms?LAYERS=ni_dop20&" + WMS,
               "(c) GeoBasis-DE/LGLN (2026) CC BY 4.0, Niedersachsen DOP20, data changed", (51.29, 6.65, 53.90, 11.60), "export", False),
    "de_berlin": ("https://gdi.berlin.de/services/wms/truedop_2024?LAYERS=truedop_2024&" + WMS,
                  "Geoportal Berlin TrueDOP 2024 (dl-de/zero-2-0)", (52.33, 13.08, 52.68, 13.77), "export", False),
    "de_hessen": ("https://www.gds-srv.hessen.de/cgi-bin/lika-services/ogc-free-images.ows?LAYERS=he_dop20_rgb&" + WMS,
                  "HVBG Hessen DOP20 (free use under the Hesse geodata law, HVGG), data changed", (49.39, 7.77, 51.66, 10.24), "export", False),
    "de_sh": ("https://dienste.gdi-sh.de/WMS_SH_DOP20col_OpenGBD?LAYERS=sh_dop20_rgb&" + WMS,
              "(c) GeoBasis-DE/LVermGeo SH/CC BY 4.0, data changed", (53.35, 7.85, 55.10, 11.35), "export", False),
    # (M-V burns its copyright into every answer's top-left corner: MARGIN)
    "de_mv": ("https://www.geodaten-mv.de/dienste/adv_dop?LAYERS=mv_dop&" + WMS, "(c) GeoBasis-DE/M-V 2025 (CC BY 4.0), data changed",
              (53.10, 10.59, 54.69, 14.42), "export", False),
    # (its layer holds Berlin too: de_berlin's TrueDOP comes first there)
    "de_bb": ("https://isk.geobasis-bb.de/mapproxy/dop20c/service/wms?LAYERS=bebb_dop20c&" + WMS,
              "(c) GeoBasis-DE/LGB, dl-de/by-2-0, data changed", (51.36, 11.26, 53.56, 14.77), "export", False),
    "de_st": ("https://www.geodatenportal.sachsen-anhalt.de/wss/service/ST_LVermGeo_DOP_WMS_OpenData/guest?"
              "LAYERS=lsa_lvermgeo_dop20_2&" + WMS, "(c) GeoBasis-DE / LVermGeo ST, dl-de/by-2-0, data changed",
              (50.94, 10.56, 53.04, 13.19), "export", False),
    "de_sn": ("https://geodienste.sachsen.de/wms_geosn_dop-rgb/guest?LAYERS=sn_dop_020&" + WMS,
              "Quelle: GeoSN, dl-de/by-2-0, data changed", (50.17, 11.87, 51.69, 15.04), "export", True),
    "de_th": ("https://www.geoproxy.geoportal-th.de/geoproxy/services/DOP20?LAYERS=th_dop&" + WMS,
              "(c) GDI-Th (CC BY 4.0), data changed", (50.20, 9.87, 51.65, 12.65), "export", False),
    # Saarland before Rhineland-Palatinate, whose box holds it
    "de_saarland": ("https://geoportal.saarland.de/freewms/dop2026?LAYERS=sl_dop20_rgb&" + WMS,
                    "(c) GeoBasis DE/LVGL-SL (2026), dl-de/by-2-0, data changed", (49.11, 6.36, 49.64, 7.41), "export", False),
    "de_rp": ("https://geo4.service24.rlp.de/wms/rp_dop20.fcgi?LAYERS=rp_dop20&" + WMS,
              "(c) GeoBasis-DE / LVermGeoRP (2026), dl-de/by-2-0, http://www.lvermgeo.rlp.de [Daten bearbeitet]",
              (48.97, 6.11, 50.94, 8.51), "export", False),
    # --- Asia / Oceania / Americas -------------------------------------------------------------------------------
    "japan": ("https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg", "Made by processing GSI Japan (Geospatial Information Authority of Japan) "
              "seamless photo tiles; GRUS satellite imagery (c) Axelspace",
              (24.0, 122.9, 45.6, 146.0), "xyz", False),
    # LandsD Imagery Map API: outside Hong Kong it serves a coarse fill (Shenzhen, the estuary), not blank tiles
    "hongkong": ("https://mapapi.hkmapservice.gov.hk/gs/api/v1.0.0/xyz/imagery/WGS84/{z}/{x}/{y}.png",
                 "Aerial Photograph from Lands Department", (22.13, 113.82, 22.57, 114.45), "xyz", False),
    "au_nsw": ("https://maps.six.nsw.gov.au/arcgis/rest/services/public/NSW_Imagery/MapServer/tile/{z}/{y}/{x}",
               "(c) Spatial Services NSW (the dataset record states: "
               "Creative Commons Attribution), data changed", (-37.6, 140.9, -28.1, 153.7), "xyz", False),
    "au_tas": ("https://services.thelist.tas.gov.au/arcgis/rest/services/Basemaps/Orthophoto/MapServer/tile/{z}/{y}/{x}",
               "theLIST orthophoto (the service states: Creative Commons "
               "BY-NC-ND 3.0 AU (c) State of Tasmania)", (-43.7, 143.8, -39.5, 148.5), "xyz", False),
    "ontario": ("https://ws.geoservices.lrc.gov.on.ca/arcgis5/rest/services/AerialImagery/"
                "GEO_Imagery_Data_Service_2018to2022/ImageServer/exportImage?" + ARCGIS_EXPORT,
                "Ontario GEO imagery (Open Government Licence - Ontario)", (41.7, -95.2, 56.9, -74.3), "export", False),
}
