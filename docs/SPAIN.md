# España: aspecto regional

Desactivado por defecto. Solo funciona desde el código fuente (el `.exe` publicado no lo lleva).

![Casas por zona](spain_houses_preview.jpg)
![Frentes de calle por tipología y ciudad](spain_towns_preview.jpg)
![Cascos y ensanches por zona](spain_zones_preview.jpg)
![Construcciones tradicionales](spain_traditional_preview.jpg)

Las imágenes son renders de las mallas y texturas generadas, fuera del juego.

## Activar

```sh
python tools/build_traditional_es.py --overpass        # una vez: molinos, hórreos, silos… (ver abajo)
BNE_ES_HOUSES=on BNE_CATASTRO=on ./run_server.sh
```

En PowerShell: `$env:BNE_ES_HOUSES="on"; $env:BNE_CATASTRO="on"; .\run_server.bat`. Usa el Python de `.venv`.

| Variable | Efecto |
|---|---|
| `BNE_ES_HOUSES=on` | Estilo por zona en todos los edificios, casas con modelo propio, espadañas y construcciones tradicionales. También lo enciende *Ajustes > Experimental > French and European road scenery* |
| `BNE_CATASTRO=on` | Plantas, uso y año de cada edificio desde el Catastro (8 peticiones por celda de mapa, una sola vez) |

## Cómo se decide el aspecto

`server/data/es_styles.json` tiene dos listas:

- `rules`: la primera que cumple provincia, altitud (`min_alt`, `max_alt`) y posición (`min_lat`, `max_lon`…) da la zona.
- `regions`: 26 zonas. `families` son los pesos de cada muro; `front`, las cuotas de galería, solana, balcón de hierro o
  balcón canario; `plinth`, el zócalo; `urban`, las cuotas de ladrillo, cubierta plana y piedra del resto de edificios.

Se puede afinar una comarca sin tocar código: el contenido del fichero entra en la clave de la caché y las teselas se
rehacen solas. Las cuotas son ajustes visuales, no estadísticas. Lo que diga el mapa (material, color, plantas,
cubierta) manda siempre. Con año de construcción, una casa posterior a 1965 casi nunca sale de adobe o entramado.

## Edificios urbanos

`server/spaintown.py` clasifica cada edificio de pisos y `server/spaintown_mesh.py` lo dibuja. Todo lo ajustable está en
`server/data/es_typology.json`:

- `rules`: la primera que cumple año, plantas, ancho de fachada, medianería y casco antiguo da el tipo: `casco`,
  `ensanche`, `popular`, `posguerra`, `bloque`, `pau` o `torre`.
- `types`: los valores nacionales de cada tipo (altura de planta, balcones, persianas, remate, toldos…). Sin paleta propia
  (`walls: null`) toma los colores de la zona de `es_styles.json`.
- `cities`: lo que cambia cada ciudad. Hay perfil de Barcelona, Madrid y València con sus áreas metropolitanas (61
  municipios).
- `zones`: el aspecto urbano de cada una de las 26 zonas donde no hay perfil de ciudad (`"*"` a todos los tipos y luego
  el tipo): cal, albero y forja en Andalucía; galerías y zócalo de granito en Galicia; miradores y sillería en el
  Cantábrico y el País Vasco; ladrillo en el valle del Ebro y Tierra de Campos; marés y persiana verde en Mallorca;
  color y balcón de madera en Canarias (`iron_rgb`: el color de rejas y barandillas); modernismo en Melilla…
- `old_towns`: 50 cascos históricos fuera de los barrios de idealista18 (Sevilla, Cádiz, Toledo, Salamanca, Santiago,
  Bilbao, Zaragoza, Palma, Las Palmas…), como círculos de centro y radio. Dentro, la época de un edificio sin año sale de
  `old_town_era` (sobre todo anterior a 1940) y lo anterior a 1940 es `casco`. Son una aproximación visual: el centro de
  cada uno cae en su provincia (`test_spain_places`), pero los radios no siguen el perímetro oficial.
- `ensanches` (13: Abando, el centro de Donostia, los ensanches de Pamplona, A Coruña, Vigo, Palma, Melilla…) y
  `resorts` (30 de la costa turística: Benidorm, Torremolinos, Marbella, Salou, Lloret, Playa del Inglés, Playa de
  las Américas…), igual que los cascos, con su época (`ensanche_era`: sobre todo 1900-1939; `resort_era`: 1960-1999).
  La costa turística tiene además su aspecto (`resort_look`): revoco blanco, terrazas corridas, barandilla de vidrio
  u obra y toldos. Si un punto cae en varios, manda el casco, luego el ensanche y luego la costa.

La zona se decide por la posición de cada edificio, no por el centro de su tesela: antes una tesela entera tomaba una
sola zona, con hasta una tesela de error en el borde de una provincia o de una zona.

**Añadir un casco, un ensanche o un pueblo de costa**: una línea en `old_towns`, `ensanches` o `resorts` con su provincia. **Añadir una ciudad**: una entrada en `cities` con los códigos INE y lo que difiera, y `tools/build_spain_towns.py` para
regenerar `es_towns.bin`. No hace falta código.

**Época sin año conocido.** Se sortea, siempre igual para el mismo edificio, con
P(época | barrio, plantas) ∝ P(época | barrio) · P(plantas | época, ciudad). Los recuentos de 277 barrios salen de
idealista18 (`es_barrios.json`). Validación cruzada de 5 particiones sobre esos mismos datos (65.574 edificios, fachada fija de 12 m y
medianería supuesta):

| Acierto del tipo en un edificio concreto | Barcelona | Madrid | València |
|---|---|---|---|
| Sorteo con la mezcla nacional | 34 % | 35 % | 37 % |
| Sorteo con barrio y plantas | 44 % | 46 % | 46 % |
| Tipo más probable (no se usa: uniformiza el barrio) | 59 % | 57 % | 57 % |

Es decir: la mezcla del barrio sale bien, el edificio concreto falla más de la mitad de las veces. Con
`BNE_CATASTRO=on` el año es el real y no hay sorteo.

**Geometría.** Solo se modelan los muros que dan a una calle. Los patios y traseras usan la hoja de ventanas general, y las
medianeras quedan ciegas. Las barandillas son un cuadrilátero con textura recortada por alfa.

## Suelo urbano

WorldCover marca el suelo edificado (clase 50) y el juego lo pintaba como tierra o césped con matas en el 90 % de los
climas húmedos: la acera de 15 m del Passeig de Gràcia salía como arena. En España, con `BNE_ES_HOUSES`:

- `surface.spain_paving`: el material del terreno edificado pasa a adoquín (`PAVERS`), con un 12 % de manchas de césped
  (`spainhouses.URBAN_LAWN_SHARE`) para parques y alcorques que el mapa no trae.
- `genground.base_kinds`: el mismo suelo es `CONCRETE` (pavimento claro) en lugar de `BUILT`, y `genground.spain_pavement`
  aclara el color de la foto en esos texeles (en una calle estrecha, la foto de 10 m son tejados y sombras).
- `spainhouses.in_spain`: el contorno de provincias, vectorizado por celdas de 0,002°, para que Perpiñán, Andorra,
  Gibraltar o Portugal no cambien. Fuera de España, o con la opción apagada, el resultado es idéntico (prueba
  `GroundTest`).

## Edificios sin altura ni tipo

En el centro de Madrid el 80 % de las huellas no trae plantas ni altura, y muchas no tienen tipo. Antes caían en el
edificio genérico (ladrillo y ventanas de guillotina). Ahora:

- Un edificio sin tipo, o un hotel, comercio u oficina, **entre medianeras** toma la época y las plantas de su barrio.
  Uno suelto sin tipo (garaje, caseta) sigue siendo el genérico.
- Un hotel o comercio sin año toma la época del barrio; si sale moderno, se queda el genérico.
- En un casco histórico la época se inclina hacia la antigua (`old_town_era`) aunque el barrio tenga su propio reparto.
- Fuera de las ciudades con barrios (Sevilla, Zaragoza…), un casco, ensanche o costa turística usa sus propias plantas
  (`old_town_floors`, `ensanche_floors`, `resort_floors` en `es_typology.json`).

Efecto, con `buildings.plan` sobre huellas reales en 250 m: Callao (Madrid) de 73 genéricos a 29 de 266; casco de
Sevilla, de 479 a 175 de 721.

## Construcciones tradicionales

`server/traditional.py` dibuja molino manchego, hórreo asturiano y gallego, palomar, silo de la Red Nacional, torre
vigía, faro y plaza de toros. Las posiciones salen de `server/data/traditional_es.npz`, **que no viene en el
repositorio**: lo genera `tools/build_traditional_es.py` con

- `--btn CARPETA`: GeoPackage de la BTN del IGN (tema «Poblaciones y construcciones»). Da contorno y orientación.
- `--overpass` u `--osm FICHERO.json`: OpenStreetMap.

Si el punto cae en un edificio mapeado, el modelo ocupa su contorno. Si no, usa su tamaño y rumbo.

## Coste

Una casa cercana tiene unos 600 triángulos (62 con el generador general) y tarda 1,6 ms en mallarse con su LOD (0,1 ms).
De lejos baja a 100-500. En teselas densas se simplifican antes las más pesadas (`prepared_parts`).

Edificios urbanos, medido en ocho teselas de 256 m con huellas reales de Madrid (14 a 353 edificios): de cerca, entre 1,3 y 2,4 veces
los triángulos del generador general (Lavapiés, de 66.300 a 117.700); de lejos, menos que él (de 19.700 a 14.600). El
mallado pasa de 5-35 ms a 41-235 ms por tesela. Si no caben en las cuatro mallas, primero pierden detalle las fachadas más
pesadas y solo después se quedan en la hoja de ventanas.

Un modelo español que falle no tumba la tesela: ese edificio se dibuja liso (muros de su color y tapa plana) de cerca,
de lejos y en colisión, se cuenta y el registro del servidor lo nombra (`es-houses: <tipo>: <error> drawn plain`).
Lo mismo al decidir su aspecto: si falla, conserva el del generador general (`es-houses: plan: <error> kept the stock
look`); y si falla el cálculo de medianeras, la tesela se construye sin ellas (`party walls: <error> left out`). La
autoprueba del juego da `FAIL` en cuanto hay alguno de estos fallos en las teselas cargadas.

Las alturas incoherentes se resuelven así: en las casas mandan los metros cuando dan menos de 2,3 m o más de 4,2 m por
planta (máximo 3 plantas); en los bloques mandan las plantas, a la altura más cercana con plantas de 2,55 a 4,8 m.
`building:levels=0` (un tejadillo sobre pilares en OSM) no cuenta como número de plantas.

`test_spain_check.RobustTest` construye 2.400 edificios con las huellas y etiquetas más raras del mapa (astillas,
vértices repetidos, anillos al revés, 0 y 60 plantas, 1 y 200 m, partes a medio mapear) en 21 lugares de España: ningún
fallo atrapado, vértices finitos y plantas habitables. Fuera de la suite se pasaron más de 60.000 con el mismo
generador.

## Comprobarlo en el juego

1. **Antes de abrir el juego**: `python tools/check_spain.py`. Construye en los 17 puntos de abajo una calle de pisos y
   una casa como lo haría una tesela y dice `PASS` o qué falla (ciudad, tipos esperados, triángulos, materiales, modelos que
   fallan). `--json salida.json` guarda las cifras.
2. **Instala con `install.py`**: las texturas `.dds` de `es_houses` se generan al instalar; sin ellas el juego no las tiene.
3. **En el juego**, con «French and European road scenery» activado (pide reiniciar), en la consola (`~`):
   ```lua
   extensions.load('beamngEarth_esselftest')
   beamngEarth_esselftest.run()      -- aquí: materiales cargados, sus .dds, el servidor, las mallas de alrededor, beamng.log
   beamngEarth_esselftest.tour()     -- los 17 puntos: comprobaciones, tiempos de fotograma y una captura de día y de noche
   ```
   Cada punto acaba en líneas `PASS` / `FAIL` (también en `beamng.log`, etiqueta `esselftest`). La gira escribe
   `settings/beamngEarth/es_selftest_on.json` y las capturas en `screenshots/beamng_earth_es/`.
4. **FPS con y sin**: repite la gira con el ajuste desactivado (`es_selftest_off.json`) y luego
   `beamngEarth_esselftest.compare()`.

Lo que la gira no puede juzgar y hay que mirar en las capturas: que las barandillas no parpadeen al alejarse, las fachadas
de noche y que los edificios se parezcan a los de cada barrio.

| Punto | Lat, lon | Qué mirar |
|---|---|---|
| `eixample` | 41.3935, 2.1650 | Ensanche, chaflanes, tribunas |
| `raval` | 41.3800, 2.1690 | Casco, calles estrechas, persianas |
| `hospitalet` | 41.3620, 2.1070 | Perfil metropolitano sin barrio |
| `salamanca` | 40.4262, -3.6800 | Balcón corrido, teja, áticos |
| `lavapies` | 40.4090, -3.7015 | La tesela más cargada |
| `aluche` | 40.3910, -3.7560 | Bloque, toldos verdes |
| `sanchinarro` | 40.4920, -3.6600 | PAU |
| `valencia_gran_via` | 39.4640, -0.3680 | Miradores, color |
| `cabanyal` | 39.4690, -0.3270 | Azulejo, casa baja |
| `zaragoza` | 41.6520, -0.8800 | Casco sin perfil de ciudad, ladrillo |
| `sevilla` | 37.3900, -5.9930 | Casco: cal, albero, forja |
| `a_coruna` | 43.3693, -8.3990 | La Marina: galerías |
| `bilbao` | 43.2630, -2.9350 | Abando: miradores, bajos de sillería |
| `las_palmas` | 28.1000, -15.4140 | Vegueta: color, balcón de madera |
| `melilla` | 35.2930, -2.9410 | Ensanche modernista |
| `benidorm` | 38.5370, -0.1240 | Costa turística: torres, terrazas, vidrio |
| `albacete` | 38.9943, -1.8585 | Control: sin perfil ni casco |

## Comparado con la realidad (1.11.5, Street View)

Visto en el juego el 21-12-2026 en Madrid (Callao, Gran Vía), Barcelona (Passeig de Gràcia, Aragó) y Sevilla (casco):

| Qué | Antes | Ahora |
|---|---|---|
| Aceras y suelo urbano | Arena o césped con matas | Adoquín y baldosa clara |
| Fachadas de casco y ensanche | Muchas de ladrillo americano | Mayoría con balcones, persianas y colores de la zona |
| Cubiertas en Sevilla | — | Teja árabe, cal y albero; vista aérea coherente |

Sigue sin resolver (no es solo de España, o necesita más trabajo):

- Semáforos: el pórtico americano (`s_trafficlight_boom_sn`) en todas partes; en España son báculos o columnas.
- Pasos de peatones: el dibujo de EE. UU. en todos los brazos del cruce; en España son bandas sin borde y solo donde
  el mapa marca `crossing`.
- Calles de coexistencia (`living_street`, p. ej. Calle Sales y Ferré, Sevilla): llevan bordillo enrasado con una
  rigola oscura a cada lado; en la realidad suelen ser plataforma única.
- Ensanche de Barcelona: el chaflán y la altura uniforme se ven, pero hay bloques de ladrillo oscuro de posguerra en
  plena Dreta de l'Eixample, donde casi todo es de 1870-1930.
- Con *Local road state* activado las calzadas y aceras se ven mojadas con tiempo seco en algunas sesiones; en otra con
  el servidor recién arrancado no hubo ningún cambio de color. No es específico de España.

## Barcelona y Santa Coloma (segunda pasada, 21-12-2026)

Recorrido por 30 puntos con la capa activada (Plaça de Catalunya, Rambla, Gòtic, Glòries, Port Vell, Montjuïc, Park
Güell, Sagrada Família, Bunkers del Carmel, Ronda Litoral, Nus de la Trinitat, Plaça d'Espanya, Arc de Triomf, Casa
Batlló, Pedrera, Camp Nou, Hotel Arts, Santa Coloma de Gramenet), comparado con Street View. Corregido, solo en España:

| Qué | Antes | Ahora |
|---|---|---|
| Vías en túnel o en puente (`genground.lines`) | El balasto del túnel de FGC cruzaba Plaça de Catalunya | Se corta en sus tramos de túnel y puente |
| Calles de coexistencia | Bordillo con rigola oscura | Plataforma única, rigola clara y adoquín |
| Depósito de agua bajo (Turó de la Rovira) | Torre de celosía americana encima | El edificio mapeado, sin torre |
| Piezas con patio (Camp Nou) | Disco macizo con tapa azul | Gradas abiertas al campo (verificado en el juego) |
| Césped dentro de una plaza | Pavimentado (Plaça de Catalunya) | Verde en los datos; en el juego aún sale asfalto (ver abajo) |

Visto y sin corregir todavía: semáforos de pórtico americano; escalones y astillas entre la plaza y la acera en la
Rambla; parches en Glòries; costa en dientes de sierra en el Port Vell y el Litoral; muros ciegos y rocas en las
laderas (Ronda de Dalt, Santa Coloma alta); el Pont de Can Peixauet con dos pórticos en vez de su mástil único con
tirantes rojos.

Césped de Plaça de Catalunya, lo que se sabe: `surface.paint_plazas` pinta en el servidor 8.573 muestras de césped
en el bloque de la plaza (el proceso tiene la capa activada y encuentra los 27 céspedes), pero el terreno del juego
sigue dando `bngEarthGroundAsphalt` y `Pavers` en una rejilla de 900 puntos sobre la plaza, sin ningún `Lawn`, y la
malla de la plaza (`plazas.mesh`, asfalto `road_asphalt_2lane` con sus marcas) sigue encima. No es el plegado de capas
(`BNE_LAYER_FOLD=off` da lo mismo) ni la caché de bloques (`code_key` incluye `surface.py` y `plazas.py`). Falta
seguir el índice de materiales después de `paint` dentro de `build_block` y ver de qué teselas sale la malla.

Semáforos: el único semáforo de columna de los recursos comunes del juego (`art/shapes/objects/trafficlight_city1`) usa
el material `trafficlight-material`, no `instanced_trafficlight`, así que sus luces no se encenderían con la IA
(`navgraph.lua` cambia el color de la instancia). Hace falta un modelo propio o adaptar ese.

Rotondas: Plaça de Tetuan, Francesc Macià y tres de Santa Coloma encajan bien con sus calles (anillo, isleta, bordillos
y alturas). La que falla es **Plaça de Monterrey**, donde el Pont de Can Peixauet llega a Barcelona: en la realidad es
una losa continua sobre la Ronda Litoral, que el mapa marca como túnel; Earth deja la ronda en zanja abierta y dibuja
la plaza como tableros sueltos, porque Overture marca como puente solo algunos tramos del anillo (`w727309203`,
`w531161678`...) y otros no (`w727309201`). Arreglarlo es cosa de la red de carreteras (rangos de nivel de un anillo y
falsos túneles), no de la capa España.

## Santa Coloma: precipicios falsos (tercera pasada, 22-12-2026)

Comparado el terreno del juego con el MDT05 del IGN en 800 x 800 m alrededor de 41,4550, 2,2090: RMSE 6,3 m, y las
calles del noreste hasta +28 m por encima, en líneas rectas (el terreno libre coincide). Una calle empinada de verdad,
como el Carrer d'en Gaspar (13 %, 40 -> 66 m en 200 m), acababa contra una pared al llegar a la de abajo.

Causa: `grading.ramp_envelope`. Un cruce elevado 5 m en la Avinguda Pallaresa (41,4595, 2,2135) es un nodo «roto».
Desde él, el suelo de cada calle unida era la altura del nodo menos el 6 % de la distancia, y las calles con cuesta
propia mayor del 12 % se rellenaban hasta esa línea. Así el ramal `w32474618` acababa a 67,1 m donde el suelo está a
40,5. Lo confirma `BNE_RAMP_ENVELOPE=off`: el ramal se queda en 40,5. Las otras variables (`BNE_TUNNEL_BURY`,
`BNE_GRADESEP`, `BNE_TUNNEL_CHAINS`) no cambian nada.

Arreglo (`BNE_RAMP_EXCESS`, `es` por defecto: solo en las celdas de España con la capa activada): el nodo sube cada
calle solo en su **exceso** sobre la altura propia de esa calle allí (su perfil antes de cualquier rampa), y lo reparte
al 6 %. Una calle empinada conserva su pendiente y vuelve a su perfil a 5 / 0,06 = 83 m del cruce. Con `on` se aplica en
todo el mundo; con `off`, como antes. Prueba: `test_ramp_envelope.SteepStreetExcessTest`; plan sin el juego: el ramal
en 40,5 m (suelo 40,5) y el Carrer d'en Gaspar a +0,4 m. **En el juego** (`BNE_RAMP_EXCESS=on`), la misma rejilla de
800 x 800 m contra el MDT05: RMSE de 6,26 a 0,81 m, error medio de +2,42 a +0,21 m, puntos a más de 6 m de 829 a 4
(quedan +9 m junto al Besòs, en 41,4565, 2,2055, sin mirar). La calle sube la ladera sin pared.

## Pendiente de comprobar

- En el juego solo se ha mirado el aspecto (capturas). Ni FPS ni colisiones. La cobertura de alfa de las
  barandillas se mantiene hasta el mip de 32 px y la malla lejana no las lleva, pero el parpadeo solo se ve en el juego.
- Barcelona y València solo se han probado con solares sintéticos; Madrid, con huellas reales de 8 teselas.
- Las cuotas de balcones, colores, miradores o esgrafiado de cada ciudad y de cada zona son criterio visual, sin muestreo
  de fachadas. Los círculos de `old_towns`, `ensanches` y `resorts` son aproximados (centro y radio, no el perímetro real).
- idealista18 son anuncios de 2018, no un censo, y el Catastro redondea años antiguos (1900, 1940, 1950).
- La respuesta en vivo del Catastro: el servicio contesta, pero el lector solo se ha probado con GML reales guardados (dos parcelas; no se incluyen por la licencia). El texto
  exacto que devuelve para una zona sin edificios es una suposición (`catastro._unpack`).
- La consulta Overpass de la herramienta no se ha ejecutado contra el servidor.
- Los nombres de tabla de la BTN (`BTN_0513S`…) siguen la especificación, no un fichero descargado.
- Borde de provincia con unos 200 m de error, y las casas de planta irregular usan el estilo de zona sin modelo propio.
