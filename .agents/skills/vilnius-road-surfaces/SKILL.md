---
name: vilnius-road-surfaces
description: >-
  Maintains Vilnius road and plaza surface differentiation in BeamNG.Earth so
  smooth pavers (Gedimino pr.), bumpy Old Town cobblestones (Pilies/Didžioji/Vokiečių g.),
  and red brick alleys use distinct physics groundTypes and DecalRoad textures. Use when
  tuning road surface classification in roads.py or terrain material mapping in surface.py.
---

# Vilnius Road Surface Differentiation

Prevents `BeamNG.Earth` from collapsing all stone/brick OSM `surface=*` tags into a single bumpy `cobble` material or hiding cobbles under `ROADS_IN_GROUND=1`.

## Key Files
- Classification & DecalRoad look: `BeamNG.Earth/server/roads.py` (`SMOOTH_PAVER_SURFS`, `BRICK_SURFS`, `_cobble_subtype`, `surface_material_kind`, `look_of`, and line ~15475 `ROADS_IN_GROUND` DecalRoad filter)
- Terrain material table: `BeamNG.Earth/server/surface.py` (`MATERIALS`, `ROAD_MATERIAL`, `ROAD_ORDER`)

## Surface Mapping
| Surface Subtype | Trigger (`_cobble_subtype`) | Terrain Material (`groundType`) | DecalRoad Mesh (Drawn even with `ROADS_IN_GROUND=1`) |
| :--- | :--- | :--- | :--- |
| **Smooth pavers** | `paving_stones`, `paver*`, `flagstone*`, `tiles`, `stone*`, or `sett` on `trunk`/`primary`/`secondary` (e.g. Gedimino pr.) | `bngEarthGroundPavers` (`ASPHALT_OLD`) | `italy_sidewalk_tiles` |
| **Old Town cobbles** | `cobblestone`, `unhewn_cobblestone`, or `sett` on minor/living streets (e.g. Pilies, Didžioji, Vokiečių, Šv. Jono g.) | `bngEarthGroundCobble` (`COBBLESTONE`) | `italy_cobblestone` |
| **Red brick** | `bricks` | `bngEarthGroundBrick` (`COBBLESTONE`) | `bne_sidewalk_brick` |

## Important Invariant
- Keep `and spec.kind != "cobble"` on the `ROADS_IN_GROUND` skip condition in `roads.py` (`if ROADS_IN_GROUND and not (DIRT_STRIPS and spec.kind in DIRT_LOOK) and spec.kind != "cobble": continue`) so stone/brick DecalRoad strips draw visibly over the 1 m terrain photo.

## Verification
Run a read-only check against cached `mapcells` (`54.678, 25.270` to `54.692, 25.296`) using `roads.road_specs(f)`, `roads.surface_material_kind(sp)`, `surface.ROAD_MATERIAL`, and `roads.look_of(sp)["m"]`.
