//! An archetype applied to one building (`make`), every choice a hash of the seed.
use crate::citypack::hash::{h01, Key};
use crate::citypack::model::{Building, Design, Extras, Look};
use crate::citypack::pick::{pick, weighted};
use crate::citypack::tables::{Archetype, Tables};

/// The mapped floors, else from the mapped height, else a hashed pick in the archetype's range (biased low); at most
/// `max_floors` (pack.json).
pub fn floors_of(a: &Archetype, b: &Building, max_floors: Option<i64>) -> i64 {
    let n = if let Some(f) = b.floors.filter(|f| *f != 0) {
        f
    } else if let Some(h) = b.height.filter(|h| *h != 0.0) {
        1 + ((h - a.ground_h) / a.floor_h).round_ties_even() as i64
    } else {
        let [mut lo, mut hi] = a.floors;
        if let Some(fb) = b.floors_band {
            let (l, h) = (lo.max(fb[0]), hi.min(fb[1]));
            [lo, hi] = if l <= h { [l, h] } else { fb };
        }
        let x = h01(b.seed, &[Key::S("floors")]);
        lo + ((hi - lo + 1) as f64 * (x * x)) as i64
    };
    max_floors.map_or(n, |m| n.min(m)).max(1)
}

pub fn make(t: &Tables, name: &str, b: &Building, family_name: Option<&str>) -> Design {
    let a = &t.archetypes[name];
    let s = b.seed;
    let floors = floors_of(a, b, t.pack.max_floors);
    let fams: Vec<(usize, f64)> = a.families.iter().enumerate().map(|(i, f)| (i, f.weight)).collect();
    let fam = family_name
        .and_then(|n| a.families.iter().find(|f| f.name == n))
        .unwrap_or_else(|| &a.families[*weighted(&fams, s, "upper")]);
    let (palette, roofs, roof_looks) = (
        fam.palette.as_ref().unwrap_or(&a.palette),
        fam.roof.as_ref().unwrap_or(&a.roof),
        fam.roof_look.as_ref().unwrap_or(&a.roof_look),
    );
    let roof = if ["flat", "gabled", "hipped"].contains(&b.roof_shape.as_str()) {
        b.roof_shape.clone()
    } else {
        weighted(roofs, s, "roof").clone()
    };
    let (roof_mat, tints) = pick(roof_looks, s, "roof mat");
    let mut roof_look = Look(roof_mat.clone(), *pick(tints, s, "roof tint"));
    if roof == "flat" {
        // a material a flat roof cannot wear (pack.json `flat_roof`)
        if let Some(look) = t.pack.flat_roof_look(&roof_look) {
            roof_look = look.clone();
        }
    }
    let tint = b.facade_rgb.unwrap_or_else(|| *pick(palette, s, "wall"));
    let sides = fam.side.as_ref().filter(|v| !v.is_empty());
    let glass = fam.upper[0].starts_with('@'); // a tile material for the upper floors: a glass wall, tinted neutral grey
    let pitch = fam.pitch.unwrap_or(a.pitch);
    Design {
        archetype: name.to_string(),
        seed: s,
        floors,
        floor_h: a.floor_h,
        ground_h: a.ground_h,
        pitch: if roof != "flat" { pitch } else { 0.0 },
        wall: Look(a.wall.clone(), if glass { [0.75, 0.76, 0.78] } else { tint }),
        roof_look,
        trim: Look(t.pack.trim.clone(), tint.map(|c| (c * 1.06).min(1.0))), // the wall's tint, a shade lighter
        ground_band: pick(&fam.ground, s, "ground").clone(),
        upper_band: fam.upper[0].clone(),
        top_band: fam.top.as_ref().filter(|v| !v.is_empty() && floors >= 3).map(|v| pick(v, s, "top").clone()),
        side_band: sides.map(|v| v[0].clone()),
        family: fam.name.clone(),
        upper_bands: fam.upper.clone(),
        side_bands: sides.cloned(),
        front: b.front,
        cornice: a.cornice,
        parapet: if roof == "flat" { a.parapet } else { 0.0 },
        balcony: a.balcony,
        setback_top: (floors >= 6 && h01(s, &[Key::S("setback")]) < a.setback_top) as i64,
        extras: Extras { tint: Some(tint), continuous: fam.continuous.unwrap_or(a.continuous), ..Default::default() },
        roof,
    }
}
