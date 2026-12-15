# Fuentes geográficas de España para BeamNG.Earth

Fecha: 2026-12-15. Estado de cada fila: **✔** comprobado hoy en la fuente enlazada · **~** conocido, sin comprobar hoy.
«Uso» dice a qué parte del mod alimenta. Nada de esto se ha probado dentro del juego.

## 1. Lo que el mod ya usa en España (no hace falta rehacerlo)

| Capa | Fuente | Dónde |
|---|---|---|
| Relieve 0,5 m / 2 m / 5 m | MDT50cm (3ª cobertura LiDAR), MDT02, MDT05 del IGN, vía Mapterhorn | `server/elevation_sources.json` (`esmdt50*`, `es2*`, `es5*`) |
| Ortofoto 25 cm | PNOA máxima actualidad, TMS | `server/imagery_regional.py` (`spain`) |
| Señales de población S-500/S-510 | OSM/Overture, tipografía CCRIGE | `server/townentry.py` |
| Medianas, hitos de arista, barandillas | Perfiles por país | `medians.py`, `delineatorprofiles.py`, `europeinfra.py` |

El hueco estaba en los **edificios** (un único estilo «mediterranean» para todo el sur de Europa, 30-46° N) y en los
**elementos propios de cada sitio**.

## 2. Edificios

| Fuente | Contenido | Acceso | Licencia | Uso | |
|---|---|---|---|---|---|
| **Catastro INSPIRE (DGC)** | `BuildingPart`: plantas sobre y bajo rasante. `Building`: uso, año, viviendas, superficie, foto de fachada | [WFS](https://www.catastro.hacienda.gob.es/webinspire/documentos/inspire-bu-WFS_en.pdf) `ovc.catastro.meh.es/INSPIRE/wfsBU.aspx`, 4 km² y 5.000 objetos por petición; [ATOM](https://www.catastro.hacienda.gob.es/INSPIRE/buildings/ES.SDGC.BU.atom.xml) por municipio | [Propia](https://www.catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf): permite uso y productos transformados, **prohíbe redistribuir el original** | Altura, uso y época de cada edificio. **Integrado**: `server/catastro.py` | ✔ |
| Catastro de Gipuzkoa | Igual, modelo INSPIRE | [WFS](https://b5m.gipuzkoa.eus/inspire/wfs/gipuzkoa_wfs_bu?service=WFS&request=GetCapabilities), [ATOM](https://b5m.gipuzkoa.eus/inspire/download/buildings.xml) | Ver metadatos | Segundo origen de `catastro.py` | ✔ |
| Catastro de Bizkaia | Igual | [WFS y ATOM](https://www.bizkaia.eus/es/inspirebizkaia) | Ver metadatos | Ídem | ✔ |
| Catastro de Álava | Igual | `geo.araba.eus/WFS_Katastroa` (WFS 1.1.0) | Ver metadatos | Ídem | ✔ |
| Catastro de Navarra | Igual | `inspire.navarra.es/services/BU/wfs` | Ver metadatos | Ídem | ✔ |
| **HISDAC-ES** | +240 rásteres de 100 m (edad, uso, densidad, 1900-2020) y +7 M centroides de los cinco catastros | [figshare](https://doi.org/10.6084/m9.figshare.22009643), [artículo](https://essd.copernicus.org/articles/15/4713/2023/) | CC BY 4.0 | Un ráster de «década mediana» cabe en la app: época por zona **sin red** y también en territorio foral | ✔ |
| Edificios INSPIRE de Cataluña (ICGC) | Edificios 1:1.000 | [ATOM](https://geoserveis.ide.cat/servei/catalunya/inspire-edificis/atom/inspire-edificis.atom.xml) | CC BY 4.0 | Huellas y alturas donde OSM es pobre | ✔ |
| Referencial Topogràfic Local (ICGC) | Edificios, vegetación, viario y elementos singulares 1:1.000, **GeoPackage 3D** | [Por municipio](https://www.icgc.cat/en/Geoinformation-and-Maps/Data-and-products/Cartographic-geoinformation/Local-Topographic-Reference) | CC BY 4.0 | Cubiertas y mobiliario medidos en Cataluña | ✔ |

## 3. LiDAR

| Fuente | Contenido | Licencia | Uso | |
|---|---|---|---|---|
| **PNOA-LiDAR 3ª cobertura** | 5 puntos/m², 10 cm en Z; [clases](https://pnoa.ign.es/resources/archivos/EspTec/Definicion_clases-LID3.pdf) con edificios, líneas eléctricas, aerogeneradores. [En publicación por zonas](https://www.ign.es/web/resources/acercaDe/Boletines/Boletin_IGN_may_2026.pdf) | CC BY 4.0 | **Formas de cubierta reales** (equivalente a `lod2roofs.py`) y cota de tableros de puente (`build_lidarz.py`) | ✔ |
| ICGC LiDAR Territorial v3 | [Cataluña completa](https://www.icgc.cat/en/ICGC/News/We-have-completed-third-LiDAR-coverage-Catalonia), más LiDAR costero | CC BY 4.0 | Ídem | ✔ |
| geoEuskadi, GRAFCAN, IDENA | LiDAR autonómico | Ver cada portal | Ídem | ~ |

Son ficheros LAZ: hay que procesarlos una vez en un constructor propio, no en el PC del jugador.

## 4. Elementos localizados

| Fuente | Contenido | Acceso | Licencia | Uso | |
|---|---|---|---|---|---|
| **BTN (IGN)** | Clases 0513S (silo, palomar, **hórreo**, invernadero), 0519S (**molino de viento**/agua), 0534S (chimenea, torre defensiva), 0555 (muralla, castillo), 0507S (plaza de toros, cueva habitable), 0516S (ermita), 0525P (cruz). [Especificación](https://www.ign.es/resources/docs/IGNCnig/BTN/ESPBTN.pdf) | GeoPackage, [Centro de Descargas](https://centrodedescargas.cnig.es/) | CC BY 4.0 | **Integrado**: `tools/build_traditional_es.py` | ✔ |
| OpenStreetMap | `man_made=windmill`, `building=granary`, `man_made=lighthouse`, `sport=bullfighting`… ([uso disperso en hórreos](https://community.openstreetmap.org/t/tagging-traditional-granaries/147603)) | Overpass, extracto Geofabrik | ODbL | **Integrado**: la misma herramienta | ✔ |
| Red Nacional de Silos | Catálogo de la Universidad de León ([España](https://buleria.unileon.es/xmlui/handle/10612/17785), [CyL](https://buleria.unileon.es/handle/10612/17782)); [667 silos construidos](https://santanderestudiospatrimonio.unican.es/index.php/sanespat/article/download/195/488/4374) | Descarga | Ver ficha | Tipología de cada silo | ✔ |
| BIC de Castilla y León | Bienes inmuebles protegidos | [datos.gob.es](https://datos.gob.es/en/catalogo/a07002862-bienes-de-interes-cultural-bic-de-castilla-y-leon-bienes-inmuebles) | Ver ficha | Qué monumentos merecen modelo propio | ✔ |
| Puertos y faros históricos | Shapefile | [EUDAT](https://b2find.eudat.eu/dataset/49e813b6-8d29-525d-a228-74dcce65352e) | Ver ficha | Faros | ✔ |
| Elementos del paisaje (SIGPAC) | Muros, terrazas, islas de vegetación, **pequeñas construcciones de arquitectura tradicional** | OGC API de la sección 6 | CC BY 4.0 | Bancales, chozos, muretes | ✔ |
| Inventario de Presas y Embalses (SNCZI) | Posición, tipo y datos técnicos | [MITECO](https://datos.gob.es/en/catalogo/e05068001-inventario-de-presas-y-embalses) | Ver ficha | Presas con forma y altura reales | ✔ |
| IAPH (Andalucía), SIPCA (Aragón), inventarios de Cataluña y Galicia | Patrimonio georreferenciado | Portal de cada comunidad | Ver cada uno | Ídem BIC | ~ |

## 5. Carretera y ferrocarril

| Fuente | Contenido | Acceso | Licencia | Uso | |
|---|---|---|---|---|---|
| **IGR Redes de Transporte (IGN)** | [9,7 M tramos, 2,02 M km](https://www.dgterritorio.gov.pt/jiide2023/pdfs/Apresentacoes/34-ES_Apresentacao_JIIDE2023.pdf), red **3D**: clase, firme, nº de carriles, sentido, titular; puntos kilométricos; 19.900 infraestructuras | [OGC API](https://api-features.idee.es/), [WFS](https://servicios.idee.es/wfs-inspire/transportes?service=WFS&request=GetCapabilities&version=2.0.0), GeoPackage | CC BY 4.0 | Cota de puentes y túneles (igual que BD TOPO en `roadz.py`), carriles, **hitos kilométricos** | ✔ |
| **NAP de la DGT** | Radares fijos, [paneles](https://nap.dgt.es/en/dataset/paneles-dgt-tiempo-real-datex2-v3-7), cámaras, recarga, tramos de riesgo, señalización vertical TN-ITS. Sin País Vasco ni Cataluña en varias capas | [Catálogo](https://nap.dgt.es/en/dataset), DATEX II v3 | Ver ficha | Radares (ya hay `radars.py`), pórticos de mensaje variable donde están | ✔ |
| Señalización vertical de Gipuzkoa | Cada señal de límite y restricción | [NAP](https://nap.dgt.es/en/dataset) | Ver ficha | Señales exactas | ✔ |
| **ADIF (IDEADIF)** | Vías, ancho nominal, uso, estaciones | [WFS](https://ideadif.adif.es/services/wfs?REQUEST=GetCapabilities&SERVICE=WFS&VERSION=2.0.0) | CC BY 4.0 | Ancho ibérico / UIC / mixto en `railways.py` | ✔ |
| Ferrocarril de la C. Valenciana | Vías por ancho, **pasos a nivel**, PK | [GVA](https://dadesobertes.gva.es/dataset/bb5ac5ec-9dbe-4a91-9d62-ff844db0431f) | Ver ficha | Pasos a nivel | ✔ |

## 6. Vegetación y cultivos

| Fuente | Contenido | Acceso | Licencia | Uso | |
|---|---|---|---|---|---|
| **SIGPAC (FEGA)** | Uso de cada recinto: OV olivar, VI viñedo, CI cítricos, FS/FY frutales, PA pasto con arbolado (dehesa), TA tierra arable, IV invernadero… y cultivo declarado | [OGC API Features](https://sigpac-hubcloud.es/ogcapi), [ATOM](https://www.fega.gob.es/atom/es.fega.sigpac.xml) GeoPackage municipal | CC BY 4.0 | Olivares y viñedos en hileras donde están (`vegetation.py` ya sabe dibujarlos desde OSM), dehesa, mar de plástico de Almería | ✔ |
| **Mapa Forestal de España** | Especies dominantes, ocupación, cobertura y estado de la masa por tesela | [MITECO](https://www.miteco.gob.es/es/biodiversidad/temas/inventarios-nacionales/mapa-forestal-espana/mfe_25.html), [WMS por formación](https://www.miteco.gob.es/gl/cartografia-y-sig/ide/directorio_datos_servicios/biodiversidad/wms-formaciones-arboladas.html) | Ver ficha | Especie real en vez de mezcla por clima: hayedo, pinar de carrasco, eucaliptal, palmeral | ✔ |

## 7. Ciudades

| Ciudad | Conjuntos | |
|---|---|---|
| Madrid | [Arbolado árbol a árbol](https://datos.madrid.es/FWProjects/egob/Catalogo/MedioAmbiente/ZonasVerdes/Ficheros/Estructura_DatosArbolado.pdf) con X, Y; [mesas](https://datos.gob.es/en/catalogo/l01280796-mobiliario-urbano-mesas), [farolas de parques](https://datos.madrid.es/FWProjects/egob/Catalogo/Energia/ficheros/EstructuraDSFarolasParquesHistoricos.pdf), [modelos homologados](https://datos.gob.es/en/catalogo/l01280796-mobiliario-urbano-y-juegos-elementos-homologados) de mobiliario | ✔ |
| Valencia | [Mobiliario urbano](https://datos.gob.es/en/catalogo/l01462508-mobiliario-urbano1) por REST (ArcGIS), CC BY 4.0 | ✔ |
| Barcelona | [Arbolado](https://datos.gob.es/es/catalogo/l01080193-inventario-de-las-especies-de-arbolado-del-atlas-de-la-biodiversidad-de-la-ciudad-de-barcelona) por especie | ✔ |
| Sevilla, Zaragoza, Bilbao, Málaga | Portales propios | ~ |

## 8. Orden recomendado

1. **Hecho en esta rama**: estilos por zona, construcciones tradicionales, Catastro.
2. **Cubiertas desde LiDAR** (3ª cobertura) con el formato de `lod2roofs.py`. Mayor salto visual pendiente; exige un
   constructor fuera de línea y alojamiento.
3. **SIGPAC** como capa de cultivos. El paisaje agrario ocupa más pantalla que los pueblos.
4. **IGR-RT** en `roadz.py` junto a BD TOPO: cota medida de puentes y túneles, e hitos kilométricos.
5. **Mapa Forestal** en un ráster de especie dominante por celda.
6. **ADIF** (anchos de vía) y **NAP** (radares y paneles).
7. **HISDAC-ES** empaquetado, para tener época sin red y en territorio foral.

Antes de abrir un PR con una fuente nueva, `CONTRIBUTING.md` pide acordarla en un issue.
