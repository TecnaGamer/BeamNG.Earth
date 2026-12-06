//! The pack's area, zones and parks without a geo crate: bbox prefilter, then ray casting with holes.
use crate::citypack::tables::{ParkPoly, Tables, ZoneProps};

/// Inside the pack's area (the union of the polygons of area.json).
pub fn in_area(t: &Tables, lat: f64, lon: f64) -> bool {
    t.area.iter().any(|p| p.contains(lon, lat))
}

/// The properties of the first zone holding the point (neighbourhoods, then zones_open.json), or None.
pub fn zone_at(t: &Tables, lat: f64, lon: f64) -> Option<&ZoneProps> {
    t.zones.iter().find(|z| z.polys.iter().any(|p| p.contains(lon, lat))).map(|z| &z.props)
}

/// The least built-up park (cover, then id) holding the point with cover at most `max_cover`.
pub fn park_at(t: &Tables, lat: f64, lon: f64, max_cover: f64) -> Option<&ParkPoly> {
    t.parks
        .iter()
        .filter(|p| p.cover <= max_cover && p.poly.contains(lon, lat))
        .min_by(|a, b| a.cover.partial_cmp(&b.cover).unwrap().then_with(|| a.id.cmp(&b.id)))
}
