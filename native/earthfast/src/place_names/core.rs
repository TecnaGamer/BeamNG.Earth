//! Local division lookup. Coordinates and score order are shared by
//! the status bar and 3D map. No disk or Python state is needed here.
use crate::dm::Dm;
use std::collections::HashSet;
pub const ZOOM: i32 = 9;
pub const M_PER_DEG: f64 = 111320.;
pub const BORDER_MARGIN: f64 = 0.5;
pub const LABELS_RADIUS: f64 = 150000.;
pub const CLASS_POP: [(&str, f64); 5] = [
    ("megacity", 5e6),
    ("city", 1e5),
    ("town", 5000.),
    ("village", 500.),
    ("hamlet", 50.),
];
pub const UNCLASSED_POP: f64 = 10000.;
pub const REACH_MIN: f64 = 1.5;
pub const REACH_MAX: f64 = 40.;
pub const REACH_R: f64 = 0.68;
pub const REACH_EXP: f64 = 0.4;
pub const REACH_K: f64 = 2.;

pub fn zoom(lat: f64) -> i32 {
    let c = lat.to_radians().dcos().max(0.01);
    (ZOOM - (1. / c).dlog2().floor() as i32).max(2)
}

fn wrap(lon: f64) -> f64 {
    (lon + 180.).rem_euclid(360.) - 180.
}

pub fn bounds(lat: f64, lon: f64, search: f64) -> (f64, f64, f64, f64) {
    let dy = search / M_PER_DEG;
    let dx = (search / (M_PER_DEG * lat.to_radians().dcos().max(0.05))).min(179.);
    let x = wrap(lon);
    (lat - dy, wrap(x - dx), lat + dy, wrap(x + dx))
}

pub fn class(name: &str) -> usize {
    CLASS_POP
        .iter()
        .position(|(key, _)| *key == name)
        .unwrap_or(CLASS_POP.len())
}

pub fn reach(pop: f64, rank: usize) -> f64 {
    let pop = if pop.is_finite() && pop > 0. {
        pop
    } else {
        CLASS_POP.get(rank).map_or(UNCLASSED_POP, |(_, v)| *v)
    };
    (REACH_K * REACH_R * (pop / 1000.).dpowf(REACH_EXP)).clamp(REACH_MIN, REACH_MAX)
}

pub struct Frame {
    pub lat: f64,
    pub lon: f64,
    cos: f64,
}
impl Frame {
    pub fn new(lat: f64, lon: f64) -> Self {
        Self {
            lat,
            lon,
            cos: lat.to_radians().dcos(),
        }
    }
    pub fn distance(&self, lat: f64, lon: f64) -> f64 {
        let x = wrap(lon - self.lon) * M_PER_DEG * self.cos;
        let y = (lat - self.lat) * M_PER_DEG;
        x.dhypot(y) / 1000.
    }
    // Border intersections historically multiply by the scale already
    // converted to km. Keep this order separate from the distance above.
    pub fn xy(&self, lat: f64, lon: f64) -> [f64; 2] {
        [
            wrap(lon - self.lon) * (M_PER_DEG * self.cos / 1000.),
            (lat - self.lat) * (M_PER_DEG / 1000.),
        ]
    }
}

/// A row is located in its source cell. Lookups need no concatenated
/// copies of the name columns in every language.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Row {
    pub cell: usize,
    pub index: usize,
}

pub struct Town {
    pub row: Row,
    pub lat: f64,
    pub lon: f64,
    pub district: bool,
    pub score: f64,
}

pub fn choose<E>(
    candidates: &[Town],
    across: &[bool],
    mut earlier: impl FnMut(Row, Row) -> Result<bool, E>,
) -> Result<Option<Row>, E> {
    let local = across.iter().any(|v| !*v);
    let mut best: Option<&Town> = None;
    for (i, t) in candidates.iter().enumerate() {
        if local && across[i] {
            continue;
        }
        if let Some(prev) = best {
            let key = (t.district, t.score);
            let prior = (prev.district, prev.score);
            if key > prior || (key == prior && !earlier(t.row, prev.row)?) {
                continue;
            }
        }
        best = Some(t);
    }
    Ok(best.map(|t| t.row))
}

pub struct Area {
    pub row: Row,
    pub kind: String,
    pub country: String,
    pub region: String,
    pub id: String,
    pub inside: bool,
}

fn one<'a>(codes: HashSet<&'a str>, hint: &'a str) -> &'a str {
    if codes.len() == 1 {
        codes.into_iter().next().unwrap_or("")
    } else if codes.contains(hint) {
        hint
    } else {
        ""
    }
}

/// Overlapping boxes rely on the nearest town's codes. With no town
/// at all a country-sized box must never label open sea.
pub fn codes<'a>(areas: &'a [Area], country: &'a str, region: &'a str) -> (&'a str, &'a str, bool) {
    let mut countries = HashSet::new();
    let mut regions = HashSet::new();
    for a in areas.iter().filter(|a| a.inside) {
        match a.kind.as_str() {
            "country" | "dependency" if !a.country.is_empty() => {
                countries.insert(a.country.as_str());
            }
            "region" if !a.region.is_empty() => {
                regions.insert(a.region.as_str());
            }
            _ => {}
        }
    }
    let unique_country = countries.len() == 1;
    let region = one(regions, region);
    let mut country = one(countries, country);
    if country.is_empty() && !region.is_empty() {
        country = region.split('-').next().unwrap_or("");
    }
    (country, region, unique_country)
}

pub fn divisions(areas: &[Area], country: &str, region: &str) -> (Option<Row>, Option<Row>) {
    let state = areas
        .iter()
        .filter(|a| !region.is_empty() && a.kind == "region" && a.region == region)
        .min_by_key(|a| &a.id);
    let nation = areas
        .iter()
        .filter(|a| {
            !country.is_empty()
                && matches!(a.kind.as_str(), "dependency" | "country")
                && a.country == country
        })
        .min_by_key(|a| (a.kind != "dependency", &a.id));
    (state.map(|v| v.row), nation.map(|v| v.row))
}

pub fn nearby((w, s, e, n): (f64, f64, f64, f64), a: [f64; 2], b: [f64; 2]) -> bool {
    let m = BORDER_MARGIN;
    !a.iter().chain(b.iter()).any(|v| v.is_nan())
        && a[0].max(b[0]) >= w - m
        && a[0].min(b[0]) <= e + m
        && a[1].max(b[1]) >= s - m
        && a[1].min(b[1]) <= n + m
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn dateline() {
        let (_, west, _, east) = bounds(0., 179.99, 25000.);
        assert!(west > 179. && east < -179.);
        assert!((Frame::new(0., 179.99).distance(0., -179.99) - 2.2264).abs() < 1e-9);
        assert_eq!(zoom(0.), 9);
    }
    #[test]
    fn influence() {
        assert_eq!(reach(f64::NAN, class("village")), REACH_MIN);
        assert_eq!(reach(1e9, class("hamlet")), REACH_MAX);
        assert!(reach(0., class("city")) > reach(0., class("town")));
    }
    #[test]
    fn same_side_first() {
        let candidate = |index, district, score| Town {
            row: Row { cell: 0, index },
            lat: 0.,
            lon: 0.,
            district,
            score,
        };
        let t = [
            candidate(2, false, 0.4),
            candidate(1, false, 0.4),
            candidate(0, true, 0.1),
        ];
        let select = |mask: &[bool]| {
            choose(&t, mask, |a, b| Ok::<_, ()>(a.index < b.index))
                .unwrap()
                .unwrap()
                .index
        };
        assert_eq!(select(&[]), 1);
        assert_eq!(select(&[true, true, true]), 1);
        assert_eq!(select(&[true, true, false]), 0);
    }
    #[test]
    fn border_filter() {
        assert!(nearby((0., 0., 1., 1.), [-1., 0.], [2., 0.]));
        assert!(!nearby((0., 0., 1., 1.), [-1., 2.], [2., 2.]));
    }
}
