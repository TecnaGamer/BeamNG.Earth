//! Modding API query policy. No Python objects here. The map's vector
//! distance expression and the persisted cursor key must agree bit for bit.
use crate::dm::Dm;
use std::collections::HashSet;
pub const RADIUS_DEFAULT_M: f64 = 1000.;
pub const RADIUS_MAX_M: f64 = 3000.;
pub const RADIUS_WIDE_MAX_M: f64 = 25000.;
pub const CACHED_CELLS_MAX: usize = 2048;
pub const LIMIT_DEFAULT: usize = 50;
pub const LIMIT_MAX: usize = 200;
pub const CATEGORIES_MAX: usize = 32;
pub const BUILDINGS_RADIUS_MAX_M: f64 = 500.;
pub const BUILDINGS_MAX: usize = 100;
pub const OUTLINE_MAX_POINTS: usize = 200;
pub const CURSOR_MAX_LEN: usize = 200;

pub struct Query {
    pub lat: f64,
    pub lon: f64,
    pub radius: f64,
    pub min_conf: f64,
    pub limit: usize,
}
impl Query {
    pub fn new(
        lat: f64,
        lon: f64,
        radius: f64,
        min_conf: f64,
        limit: f64,
        cached: bool,
        has_categories: bool,
    ) -> Result<Self, String> {
        let radius = radius.clamp(
            1.,
            if cached {
                RADIUS_WIDE_MAX_M
            } else {
                RADIUS_MAX_M
            },
        );
        if radius > RADIUS_MAX_M && !has_categories {
            return Err(format!(
                "a radius over {RADIUS_MAX_M:.0} m needs categories"
            ));
        }
        Ok(Self {
            lat,
            lon,
            radius,
            min_conf: if min_conf <= 0. { 0. } else { min_conf.min(1.) },
            limit: limit.clamp(1., LIMIT_MAX as f64) as usize,
        })
    }
}

/// Only called when the exact map-cell count exceeds the cap. Leave
/// room for the two partial cells at the edges of the bounding box.
pub fn capped_radius(lat: f64, equator_side: f64) -> f64 {
    let side = equator_side * lat.to_radians().dcos().max(0.05);
    side * ((CACHED_CELLS_MAX as f64).sqrt() - 2.) / 2.
}

pub struct Center {
    lat: f64,
    lon: f64,
    cos_lat: f64,
}
impl Center {
    pub fn new(lat: f64, lon: f64) -> Self {
        let lat = lat.to_radians();
        Self {
            lat,
            lon,
            cos_lat: lat.dcos(),
        }
    }
    pub fn distance(&self, lat: f64, lon: f64) -> f64 {
        let p2 = lat.to_radians();
        let dl = (lon - self.lon).to_radians();
        let a =
            ((p2 - self.lat) / 2.).dsin().sq() + self.cos_lat * p2.dcos() * (dl / 2.).dsin().sq();
        // np.minimum propagates NaN, f64::min doesn't.
        if a.is_nan() {
            return a;
        }
        2. * 6371000. * a.sqrt().min(1.).dasin()
    }
}
pub fn confident(conf: f64, minimum: f64) -> bool {
    conf >= minimum || (conf.is_nan() && minimum <= 0.)
}

pub struct Hit {
    pub index: usize,
    pub lat: f64,
    pub lon: f64,
    pub distance: f64,
    pub conf: f64,
}

/// Fuse confidence filtering and distance computation into a single
/// scan without allocating the intermediate trigonometric arrays.
pub fn scan(
    center: &Center,
    radius: f64,
    minimum: Option<f64>,
    count: usize,
    row: impl Fn(usize) -> (f64, f64, f64),
) -> Vec<Hit> {
    let mut out = Vec::new();
    for i in 0..count {
        let (lat, lon, score) = row(i);
        if minimum.is_some_and(|minimum| !confident(score, minimum)) {
            continue;
        }
        let distance = center.distance(lat, lon);
        if distance <= radius {
            out.push(Hit {
                index: i,
                lat,
                lon,
                distance,
                conf: score,
            });
        }
    }
    out
}

#[derive(Default)]
pub struct Categories {
    any: bool,
    exact: HashSet<String>,
    prefixes: Vec<String>,
    groups: HashSet<String>,
}
impl Categories {
    pub fn new(items: impl IntoIterator<Item = String>) -> Self {
        let mut out = Self {
            any: true,
            ..Self::default()
        };
        for item in items {
            out.any = false;
            if let Some(group) = item.strip_prefix("group:") {
                out.groups.insert(group.to_owned());
            }
            if let Some(prefix) = item.strip_suffix('*') {
                if !prefix.is_empty() {
                    out.prefixes.push(prefix.to_owned());
                }
            } else if !item.starts_with("group:") {
                out.exact.insert(item);
            }
        }
        out
    }
    pub fn direct(&self, cat: &str, tax: &str) -> bool {
        self.any
            || self.exact.contains(cat)
            || (!tax.is_empty() && self.exact.contains(tax))
            || self
                .prefixes
                .iter()
                .any(|s| cat.starts_with(s) || tax.starts_with(s))
    }
    pub fn needs_group(&self) -> bool {
        !self.groups.is_empty()
    }
    pub fn group(&self, name: &str) -> bool {
        self.groups.contains(name)
    }
}

/// Same indices as linspace(0, len - 1, OUTLINE_MAX_POINTS).round().
/// Compute the step once, multiply in that order and pin the endpoint.
pub fn outline(len: usize) -> impl Iterator<Item = usize> {
    let n = len.min(OUTLINE_MAX_POINTS);
    let step = (len.saturating_sub(1) as f64) / (OUTLINE_MAX_POINTS - 1) as f64;
    (0..n).map(move |i| {
        if n == len {
            i
        } else if i + 1 == n {
            len - 1
        } else {
            (i as f64 * step).round_ties_even() as usize
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distances() {
        let c = Center::new(0., 180.);
        assert_eq!(c.distance(0., 180.), 0.);
        assert!(c.distance(0., -180.) < 1e-6);
        assert!(c.distance(0., f64::NAN).is_nan());
        assert!(confident(f64::NAN, 0.) && !confident(f64::NAN, 0.1));
    }
    #[test]
    fn scan_filters_without_reordering() {
        let c = Center::new(0., 0.);
        let rows = [
            (0., 0., 0.5),
            (0., 1., 0.7),
            (0., 0., f64::NAN),
            (0., 0., 1.),
        ];
        let hits = scan(&c, 10., Some(0.5), rows.len(), |i| rows[i]);
        assert_eq!(hits.iter().map(|h| h.index).collect::<Vec<_>>(), vec![0, 3]);
    }
    #[test]
    fn categories() {
        let c = Categories::new(["group:food", "car_*", "park"].map(String::from));
        assert!(c.direct("park", "") && c.direct("dealer", "car_dealer"));
        assert!(!c.direct("car", "") && c.group("food"));
        assert!(!Categories::new(["*".to_owned()]).direct("x", ""));
    }
    #[test]
    fn queries() {
        assert!(Query::new(0., 0., 3000.01, 0., 2., true, false).is_err());
        let q = Query::new(0., 0., 3001., -1., 2.2, false, false).unwrap();
        assert_eq!((q.radius, q.limit, q.min_conf), (3000., 2, 0.));
        assert!(capped_radius(85., 40075016.686 / 16384.) > RADIUS_MAX_M);
    }
    #[test]
    fn thinned_rings() {
        assert_eq!(outline(0).count(), 0);
        assert_eq!(outline(1).next(), Some(0));
        let idx = outline(2001).collect::<Vec<_>>();
        assert_eq!(idx.len(), 200);
        assert_eq!((idx[0], idx[199]), (0, 2000));
        assert!(idx.windows(2).all(|p| p[0] < p[1]));
    }
}
