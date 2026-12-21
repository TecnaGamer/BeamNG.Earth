//! 3D-map label visibility, icon and naming policy. All trigonometry
//! uses the same deterministic operations as the map layers.
use crate::dm::Dm;
use std::{collections::HashMap, sync::OnceLock};
pub const WORLD_RADIUS: f64 = 4000000.;
pub const TOWN_SAME: f64 = 6000.;
pub const TOWN_DEFAULT: f64 = 12.5;
pub const STREET_MIN: f64 = 13.;
pub const STREET_RADIUS: f64 = 3500.;
pub const POI_MIN: f64 = 15.;
pub const POI_RADIUS: f64 = 1800.;
pub const POI_MAX: usize = 300;
pub const CONFIDENCE: f64 = 0.75;
pub const HOOD_MIN: f64 = 12.5;
pub const HOOD_RADIUS: f64 = 4000.;

pub struct View {
    lat: f64,
    p1: f64,
    cos: f64,
    lon: f64,
}
impl View {
    pub fn new(lat: f64, lon: f64) -> Self {
        let p1 = lat.to_radians();
        Self {
            lat,
            p1,
            cos: p1.dcos(),
            lon,
        }
    }
    pub fn distance(&self, lat: f64, lon: f64) -> f64 {
        let p2 = lat.to_radians();
        let dl = (lon - self.lon).to_radians();
        let a = ((p2 - self.p1) / 2.).dsin().sq() + self.cos * p2.dcos() * (dl / 2.).dsin().sq();
        if a.is_nan() {
            return a;
        }
        2. * 6371000. * a.sqrt().min(1.).dasin()
    }
    pub fn bounds(&self, radius: f64) -> (f64, f64, f64, f64) {
        let dy = radius / 111320.;
        let dx = radius / (111320. * self.cos.max(0.05));
        (self.lat - dy, self.lon - dx, self.lat + dy, self.lon + dx)
    }
    pub fn near_label(&self, a: (f64, f64), b: (f64, f64), spacing: f64) -> bool {
        (a.0 - b.0).abs() * 111320. < spacing && (a.1 - b.1).abs() * 111320. * self.cos < spacing
    }
}

pub fn same_town(lat: f64, lon: f64, cities: &[(f64, f64)]) -> bool {
    cities.iter().any(|&(y, x)| {
        (y - lat).abs() < 0.08
            && (x - lon).abs() < 0.12
            && View::new(lat, lon).distance(y, x) < TOWN_SAME
    })
}

pub fn town(cls: &str, pop: f64) -> (f64, f64) {
    let pop = if pop.is_finite() { pop } else { 0. };
    let zoom = TOWNS
        .iter()
        .find(|(k, _)| *k == cls)
        .map_or(TOWN_DEFAULT, |(_, z)| *z);
    let min_zoom = if pop > 0. {
        zoom.min((15. - 1.15 * pop.max(10.).dlog10()).max(3.))
    } else {
        zoom
    };
    (min_zoom, 40. - pop.max(1.).dlog10())
}

pub fn street(cls: &str) -> Option<(f64, i32)> {
    STREETS
        .iter()
        .find(|(k, _, _)| *k == cls)
        .map(|(_, z, r)| (*z, *r))
}

pub fn district(sub: &str) -> Option<(f64, f64)> {
    HOODS
        .iter()
        .find(|(k, _, _)| *k == sub)
        .map(|(_, z, r)| (*z, *r))
}

/// Build the exact-category index once. Suffix matches only apply to
/// categories without an exact entry.
pub fn poi(cat: &str) -> Option<(&'static str, f64)> {
    type Index = HashMap<&'static str, (&'static str, f64)>;
    static INDEX: OnceLock<Index> = OnceLock::new();
    let groups = INDEX.get_or_init(|| {
        let mut out = HashMap::new();
        for &(group, rank, names) in POI {
            for &name in names {
                out.entry(name).or_insert((group, rank));
            }
        }
        out
    });
    if let Some(&item) = groups.get(cat) {
        return Some(item);
    }
    SUFFIX
        .iter()
        .find(|(_, suffix)| cat.ends_with(suffix))
        .and_then(|(group, _)| {
            POI.iter()
                .find(|(k, _, _)| k == group)
                .map(|(k, r, _)| (*k, *r))
        })
}

pub fn poi_scores(group: &str, rank: f64, confidence: f64, brand: bool) -> (f64, f64) {
    let rank = rank + (1. - confidence) * 4. - if brand { 0.5 } else { 0. };
    let z = POI_MIN
        + if matches!(group, "transit" | "culture" | "park") {
            0.
        } else {
            0.7
        }
        + (1. - confidence) * 2.;
    (z, rank)
}
pub const TOWNS: &[(&str, f64)] = &[
    ("megacity", 3.0),
    ("city", 6.5),
    ("town", 9.0),
    ("village", 11.0),
    ("hamlet", 12.5),
];
pub const STREETS: &[(&str, f64, i32)] = &[
    ("motorway", 11.5, 50),
    ("trunk", 12.0, 51),
    ("primary", 13.0, 52),
    ("secondary", 13.5, 53),
    ("tertiary", 14.0, 54),
    ("residential", 14.8, 56),
    ("unclassified", 14.8, 56),
    ("living_street", 15.2, 57),
    ("pedestrian", 15.8, 58),
    ("service", 16.5, 59),
];
pub const HOODS: &[(&str, f64, f64)] = &[("macrohood", 13.3, 43.0), ("neighborhood", 14.6, 45.0)];
// Overture's historic_site and generic arts categories are intentionally omitted.
pub const POI: &[(&str, f64, &[&str])] = &[
    (
        "transit",
        70.0,
        &[
            "airport",
            "bus_station",
            "bus_terminal",
            "ferry_terminal",
            "light_rail_station",
            "metro_station",
            "railway_station",
            "subway_station",
            "train_station",
            "transportation_station",
        ],
    ),
    (
        "culture",
        72.0,
        &[
            "amusement_park",
            "aquarium",
            "arena",
            "art_gallery",
            "castle",
            "cinema",
            "concert_hall",
            "landmark",
            "landmark_and_historical_building",
            "monument",
            "movie_theater",
            "museum",
            "music_venue",
            "performing_arts_theater",
            "planetarium",
            "stadium",
            "stadium_or_arena",
            "theater",
            "theatre",
            "tourist_attraction",
            "zoo",
        ],
    ),
    (
        "park",
        72.5,
        &[
            "beach",
            "botanical_garden",
            "campground",
            "dog_park",
            "garden",
            "marina",
            "national_park",
            "nature_reserve",
            "park",
            "playground",
            "state_park",
        ],
    ),
    (
        "lodging",
        72.5,
        &[
            "bed_and_breakfast",
            "guest_house",
            "hostel",
            "hotel",
            "inn",
            "lodging",
            "motel",
            "resort",
        ],
    ),
    (
        "food",
        72.0,
        &[
            "bakery",
            "bar",
            "brewery",
            "cafe",
            "casual_eatery",
            "cocktail_bar",
            "coffee_shop",
            "deli",
            "dessert_shop",
            "diner",
            "fast_food_restaurant",
            "food_court",
            "food_truck_stand",
            "ice_cream_shop",
            "lounge",
            "pub",
            "restaurant",
            "smoothie_juice_bar",
            "sports_bar",
            "tea_room",
            "wine_bar",
            "winery",
        ],
    ),
    (
        "shop",
        73.0,
        &[
            "department_store",
            "farmers_market",
            "grocery_store",
            "market",
            "shopping",
            "shopping_mall",
            "supermarket",
        ],
    ),
    (
        "education",
        73.0,
        &[
            "college_university",
            "elementary_school",
            "high_school",
            "library",
            "middle_school",
            "school",
            "university",
        ],
    ),
    ("health", 73.0, &["hospital"]),
    ("fuel", 74.0, &["ev_charging_station", "gas_station"]),
];
pub const SUFFIX: &[(&str, &str)] = &[("food", "_restaurant"), ("shop", "_store")];
pub fn direction(word: &str) -> Option<&'static str> {
    Some(match word {
        "north" => "N",
        "south" => "S",
        "east" => "E",
        "west" => "W",
        "northeast" => "NE",
        "northwest" => "NW",
        "southeast" => "SE",
        "southwest" => "SW",
        _ => return None,
    })
}
pub fn abbrev(word: &str) -> Option<&'static str> {
    Some(match word {
        "street" => "ST",
        "avenue" => "AVE",
        "road" => "RD",
        "boulevard" => "BLVD",
        "drive" => "DR",
        "lane" => "LN",
        "court" => "CT",
        "place" => "PL",
        "terrace" => "TER",
        "parkway" => "PKWY",
        "highway" => "HWY",
        "square" => "SQ",
        "expressway" => "EXPY",
        "circle" => "CIR",
        "alley" => "ALY",
        "way" => "WAY",
        "trail" => "TRL",
        "turnpike" => "TPKE",
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn meter_distances() {
        let v = View::new(0., 180.);
        assert_eq!(v.distance(0., 180.), 0.);
        assert!(v.distance(0., -180.) < 1e-6);
        assert!(v.distance(f64::NAN, 180.).is_nan());
        assert_eq!(v.bounds(111320.), (-1., 179., 1., 181.));
        assert!(!v.near_label((0., 1.), (1., 1.), 111320.));
    }
    #[test]
    fn zoom_and_duplicates() {
        assert!(same_town(10., 20., &[(10.01, 20.)]));
        assert!(!same_town(10., 20., &[(10.07, 20.)]));
        assert_eq!(town("town", f64::NAN), (9., 40.));
        assert!(town("village", 1e6).0 < town("village", 1.).0);
    }
    #[test]
    fn icons() {
        assert_eq!(poi("historic_site"), None);
        assert_eq!(poi("store"), None);
        assert_eq!(poi("corner_store"), Some(("shop", 73.)));
        assert_eq!(poi("museum"), Some(("culture", 72.)));
        assert_eq!(poi_scores("culture", 72., 0.75, true), (15.5, 72.5));
    }
    #[test]
    fn streets() {
        assert_eq!(direction("southwest"), Some("SW"));
        assert_eq!(abbrev("boulevard"), Some("BLVD"));
        assert_eq!(street("residential"), Some((14.8, 56)));
        assert_eq!(street("footway"), None);
    }
}
