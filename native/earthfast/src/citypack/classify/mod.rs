//! The classifier: a building's Design from what is known of it and the pack's tables, or None.
pub mod area;
pub mod corridor;
pub mod design;
pub mod known;
pub mod neighbourhood;
pub mod rules;
pub mod upkeep;

use crate::citypack::hash::{h01, Key};
use crate::citypack::model::{Building, Design, Fascia};
use crate::citypack::tables::Tables;

/// A year of the era range [from, to], a hash of the seed.
pub fn inferred_year(seed: f64, era: [i64; 2]) -> i64 {
    era[0] + ((era[1] - era[0] + 1) as f64 * h01(seed, &[Key::S("year")])) as i64
}

/// The step after `classify`: `drawn` is `mesh.drawn_roof(ring, design)`, the roof the mesher really draws; a flat roof
/// cannot wear the pack's pitched-only roof materials (pack.json `flat_roof`).
pub fn set_drawn_roof(t: &Tables, d: &mut Design, drawn: &str) {
    d.roof = drawn.to_string();
    if d.roof == "flat" {
        if let Some(look) = t.pack.flat_roof_look(&d.roof_look) {
            d.roof_look = look.clone();
        }
    }
}

/// The building's Design (before `set_drawn_roof`), or None: outside the area or not the pack's (the stock generator
/// draws it).
pub fn classify(t: &Tables, b: &Building) -> Option<Design> {
    if !area::in_area(t, b.lat, b.lon) {
        return None;
    }
    let (z, zp) = rules::zone_of(t, b.lat, b.lon);
    let offset = if z.avenue.is_empty() { None } else { t.frame.offset(b.lat, b.lon) };
    let nb = zp.filter(|p| p.neighbourhood.is_some());
    let mut b = b.clone();
    b.year = b.year.filter(|y| *y != 0).or_else(|| nb.and_then(|n| n.era).or(z.era).map(|e| inferred_year(b.seed, e)));
    b.floors_band = nb.and_then(|n| n.floors);
    let district = zp.map(|p| p.district.as_str());
    let name = rules::archetype_of(t, &b, z, offset, t.frame.heritage_at(b.lat, b.lon), district, nb)?;
    let sm = known::store_at(t, b.lat, b.lon);
    let stores = &t.pack.stores;
    if sm.is_some() && stores.is_store_archetype(&name) {
        (b.floors, b.height) = (Some(1), None); // one storey: the band is the whole wall
    }
    let mut d = design::make(t, &name, &b, rules::family_of(t, &name, &b, &z.id, district).as_deref());
    upkeep::apply(t, &mut d, district, &z.id);
    if let Some(sm) = sm {
        if let Some(fb) = stores.format_band.get(&sm.format) {
            if d.ground_h >= fb.min_ground_h {
                d.ground_band = fb.band.clone();
            }
        }
        if stores.chain_family.as_ref() == Some(&d.family) {
            if let Some(f) = stores.fascia.get(&name) {
                d.extras.fascia = Some(Fascia { store: sm.chain.clone(), z0: f[0], z1: f[1], w: f[2], w_m: f[3] });
            }
        }
    }
    Some(d)
}
