"""Phase 3: Procedural Vilnius building & Soviet commie-block classifier +
Torque3D PBR material catalog generator (stdlib-only; safe for Python 3.10+ & Blender).
"""
import hashlib
import math

ORIGIN_LAT = 54.687157
ORIGIN_LON = 25.279652

# Central Vilnius default bounding box (south, west, north, east)
CENTRAL_BBOX = (54.670, 25.258, 54.702, 25.298)

# Approximate WGS84 (lat, lon) district polygons for central Vilnius
DISTRICT_POLYGONS = {
    "senamiestis": [
        (54.6745, 25.2740),
        (54.6745, 25.2960),
        (54.6830, 25.2990),
        (54.6880, 25.2930),
        (54.6885, 25.2805),
        (54.6845, 25.2745),
    ],
    "business_core": [
        (54.6920, 25.2680),
        (54.6920, 25.2860),
        (54.7010, 25.2860),
        (54.7010, 25.2680),
    ],
    "uzupis": [
        (54.6760, 25.2950),
        (54.6760, 25.3080),
        (54.6855, 25.3080),
        (54.6855, 25.2950),
    ],
    "naujamiestis": [
        (54.6690, 25.2560),
        (54.6690, 25.2780),
        (54.6860, 25.2780),
        (54.6860, 25.2560),
    ],
    "zverynas": [
        (54.6880, 25.2450),
        (54.6880, 25.2670),
        (54.6990, 25.2670),
        (54.6990, 25.2450),
    ],
}

# Deterministic weathering / renovation palettes per archetype
TINT_PALETTES = {
    "soviet_panel_5f": [
        (0.82, 0.81, 0.79),  # weathered grey
        (0.86, 0.82, 0.74),  # faded beige
        (0.84, 0.78, 0.68),  # muted ochre
        (0.88, 0.86, 0.80),  # light concrete
        (0.79, 0.84, 0.82),  # renovated pale sage
        (0.89, 0.83, 0.76),  # renovated warm cream
    ],
    "soviet_panel_9f": [
        (0.80, 0.80, 0.79),  # weathered grey
        (0.85, 0.81, 0.73),  # faded beige
        (0.82, 0.76, 0.67),  # muted ochre
        (0.87, 0.85, 0.82),  # washed concrete
        (0.84, 0.86, 0.89),  # renovated cool pastel
    ],
    "soviet_panel_12f": [
        (0.78, 0.79, 0.80),  # cool panel grey
        (0.84, 0.81, 0.75),  # warm concrete
        (0.86, 0.84, 0.81),  # light tower grey
        (0.80, 0.76, 0.70),  # weathered ochre
    ],
    "oldtown_historic": [
        (0.92, 0.86, 0.76),  # warm cream plaster
        (0.89, 0.80, 0.67),  # Vilnius ochre
        (0.88, 0.76, 0.71),  # muted terracotta rose
        (0.91, 0.90, 0.87),  # off-white lime
        (0.83, 0.85, 0.81),  # pale sage plaster
    ],
    "business_curtain": [
        (0.84, 0.89, 0.94),  # cool blue-grey glass
        (0.82, 0.86, 0.88),  # slate glass
        (0.86, 0.90, 0.88),  # teal-tinted glass
        (0.88, 0.88, 0.90),  # neutral silver glass
    ],
    "urban_general": [
        (0.88, 0.86, 0.82),
        (0.85, 0.82, 0.77),
        (0.82, 0.83, 0.84),
        (0.89, 0.84, 0.76),
    ],
}

MATERIAL_CATALOG = {
    "vilnius_panel_5f": {
        "map_prefix": "soviet_panels/panel_5f",
        "roughness": 0.88,
        "metallic": 0.0,
    },
    "vilnius_panel_9f": {
        "map_prefix": "soviet_panels/panel_9f",
        "roughness": 0.86,
        "metallic": 0.0,
    },
    "vilnius_panel_12f": {
        "map_prefix": "soviet_panels/panel_12f",
        "roughness": 0.85,
        "metallic": 0.0,
    },
    "vilnius_wall_oldtown_plaster": {
        "map_prefix": "oldtown/plaster_wall",
        "roughness": 0.90,
        "metallic": 0.0,
    },
    "vilnius_wall_glass_curtain": {
        "map_prefix": "modern/glass_curtain",
        "roughness": 0.14,
        "metallic": 0.75,
    },
    "vilnius_wall_urban_plaster": {
        "map_prefix": "urban/masonry_wall",
        "roughness": 0.88,
        "metallic": 0.0,
    },
    "vilnius_roof_clay_tile": {
        "map_prefix": "roofs/clay_tile",
        "roughness": 0.78,
        "metallic": 0.0,
    },
    "vilnius_roof_metal_seam": {
        "map_prefix": "roofs/metal_seam",
        "roughness": 0.42,
        "metallic": 0.65,
    },
    "vilnius_roof_flat_dark": {
        "map_prefix": "roofs/flat_membrane",
        "roughness": 0.92,
        "metallic": 0.0,
    },
    "vilnius_roof_slate": {
        "map_prefix": "roofs/slate_sheet",
        "roughness": 0.82,
        "metallic": 0.0,
    },
}


def _point_in_poly(lat, lon, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-15) + xi):
            inside = not inside
        j = i
    return inside


def _hash_u32(building_id, salt="vilnius"):
    digest = hashlib.sha256(f"{salt}:{building_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "little")


def latlon_to_local_m(lat, lon, origin_lat=ORIGIN_LAT, origin_lon=ORIGIN_LON):
    """Equirectangular local meters relative to the Vilnius origin (accurate to <0.1% within city)."""
    r_earth = 6378137.0
    x = math.radians(lon - origin_lon) * r_earth * math.cos(math.radians(origin_lat))
    y = math.radians(lat - origin_lat) * r_earth
    return x, y


def classify_district(lat, lon):
    for name in ("senamiestis", "business_core", "uzupis", "zverynas", "naujamiestis"):
        if _point_in_poly(lat, lon, DISTRICT_POLYGONS[name]):
            return name
    return "soviet_belt"


def _soviet_panel_tier(height_m):
    if height_m <= 21.0:
        return "soviet_panel_5f", "vilnius_panel_5f"
    if height_m <= 33.5:
        return "soviet_panel_9f", "vilnius_panel_9f"
    return "soviet_panel_12f", "vilnius_panel_12f"


def classify_building(building_id, lat, lon, height_m, year=None, building_type=None):
    """Return classification dict with district, archetype, wall_mat, roof_mat, and tint."""
    district = classify_district(lat, lon)
    btype = (building_type or "").lower()
    h = float(height_m or 0.0)
    yr = int(year) if year is not None and str(year).strip().isdigit() else None

    is_commie_year = yr is not None and 1958 <= yr <= 1991
    is_commie_height = (13.5 <= h <= 18.5) or (24.0 <= h <= 32.0) or (35.0 <= h <= 54.0)

    if is_commie_year and ("church" not in btype and "cathedral" not in btype):
        archetype, wall_mat = _soviet_panel_tier(h)
        roof_mat = "vilnius_roof_flat_dark"
    elif district == "senamiestis":
        archetype = "oldtown_historic"
        wall_mat = "vilnius_wall_oldtown_plaster"
        roof_mat = "vilnius_roof_clay_tile" if (_hash_u32(building_id, "roof") % 10) < 7 else "vilnius_roof_metal_seam"
    elif district == "business_core" and (h >= 22.0 or (yr is not None and yr >= 1995) or "office" in btype or "commercial" in btype):
        archetype = "business_curtain"
        wall_mat = "vilnius_wall_glass_curtain"
        roof_mat = "vilnius_roof_flat_dark"
    elif district == "soviet_belt" and (is_commie_height or ("apartments" in btype and h >= 12.0)):
        archetype, wall_mat = _soviet_panel_tier(h)
        roof_mat = "vilnius_roof_flat_dark"
    elif yr is None and district in ("naujamiestis", "zverynas") and is_commie_height and ("residential" in btype or "apartments" in btype or not btype):
        archetype, wall_mat = _soviet_panel_tier(h)
        roof_mat = "vilnius_roof_flat_dark"
    else:
        archetype = "urban_general"
        wall_mat = "vilnius_wall_urban_plaster"
        roof_mat = "vilnius_roof_flat_dark" if h >= 18.0 else "vilnius_roof_slate"

    tint = deterministic_tint(building_id, archetype)
    return {
        "district": district,
        "archetype": archetype,
        "wall_mat": wall_mat,
        "roof_mat": roof_mat,
        "tint": tint,
    }


def deterministic_tint(building_id, archetype):
    palette = TINT_PALETTES.get(archetype, TINT_PALETTES["urban_general"])
    idx = _hash_u32(building_id, f"tint:{archetype}") % len(palette)
    return palette[idx]


def generate_materials_json(vfs_tex_root="/levels/beamng_earth/art/shapes/vilnius_lod2/textures"):
    """Build Torque3D BeamNG main.materials.json (v1.5) for all shared trim sheet materials."""
    root = vfs_tex_root.rstrip("/")
    out = {}
    for mat_name, spec in MATERIAL_CATALOG.items():
        prefix = spec["map_prefix"]
        out[mat_name] = {
            "name": mat_name,
            "mapTo": mat_name,
            "class": "Material",
            "persistentId": f"vilnius-{mat_name}",
            "version": 1.5,
            "Stages": [
                {
                    "baseColorMap": f"{root}/{prefix}_albedo.dds",
                    "normalMap": f"{root}/{prefix}_normal.dds",
                    "roughnessMap": f"{root}/{prefix}_roughness.dds",
                    "roughnessFactor": spec["roughness"],
                    "metallicFactor": spec["metallic"],
                    "useAnisotropic": True,
                    "vertColor": True,
                }
            ],
        }
    return out
