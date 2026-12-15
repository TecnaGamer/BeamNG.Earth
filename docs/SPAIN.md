# España: aspecto regional

Desactivado por defecto. Solo funciona desde el código fuente (el `.exe` publicado no lo lleva).

![Casas por zona](spain_houses_preview.jpg)
![Frentes de calle por tipología y ciudad](spain_towns_preview.jpg)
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
  municipios). El resto usa los tipos nacionales.

**Añadir una ciudad**: una entrada en `cities` con los códigos INE y lo que difiera, y `tools/build_spain_towns.py` para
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

## Pendiente de comprobar

- Dentro del juego: nada. Ni aspecto, ni FPS, ni colisiones. Las barandillas recortadas por alfa son lo primero que mirar:
  parpadeo a distancia y mips.
- Barcelona y València solo se han probado con solares sintéticos; Madrid, con huellas reales de 8 teselas.
- Las cuotas de balcones, colores, miradores o esgrafiado de cada ciudad son criterio visual, sin muestreo de fachadas.
- idealista18 son anuncios de 2018, no un censo, y el Catastro redondea años antiguos (1900, 1940, 1950).
- La respuesta en vivo del Catastro: el servicio contesta, pero el lector solo se ha probado con GML reales guardados (dos parcelas; no se incluyen por la licencia). El texto
  exacto que devuelve para una zona sin edificios es una suposición (`catastro._unpack`).
- La consulta Overpass de la herramienta no se ha ejecutado contra el servidor.
- Los nombres de tabla de la BTN (`BTN_0513S`…) siguen la especificación, no un fichero descargado.
- Borde de provincia con unos 200 m de error, y las casas de planta irregular usan el estilo de zona sin modelo propio.
