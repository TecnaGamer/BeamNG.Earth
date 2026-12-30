//! Carriageway dimensions before street layout and wall clearance. Inputs
//! use the resolved lane count and the surface after regional corrections.
use super::{locations::Region, surfaces::Kind, widths::Values};
use std::sync::OnceLock;

// The Python server's own formulas.
#[allow(dead_code)]
#[rustfmt::skip]
#[path = "../../../../earthfast/src/specs/width.rs"]
pub(super) mod formulas;
use formulas::{
    named_flags, region_width, ClassRow, RegionTab, WidthRules, F_MTN, F_PARK, F_SEG, F_SENS,
};

pub(super) const PARKING: f64 = 2.3;
/// roads.py's WIDTH_PLATFORM_X.
const PLATFORM_X: f64 = 1.6;
const NONE: f64 = f64::NAN;

/// A class with its width, its one-way width, the width of a lane, the width
/// of an untagged two-way road in town, and its paved edge strips.
type Class = (&'static str, f64, f64, f64, f64, f64);
const CLASSES: [Class; 14] = [
    ("motorway", 11., NONE, 3.7, NONE, NONE),
    ("trunk", 9., NONE, 3.8, 13.2, NONE),
    ("primary", 8., 6.5, 3.3, NONE, NONE),
    ("secondary", 7.5, 6.5, 3.3, NONE, 0.25),
    ("tertiary", 6.5, 4., 3.1, NONE, 0.),
    ("residential", 6., 3.5, NONE, NONE, NONE),
    ("living_street", 5., 3.5, NONE, NONE, NONE),
    ("unclassified", 5.5, 3.5, NONE, NONE, 0.),
    ("service", 4., 3.5, NONE, NONE, NONE),
    ("track", 3.5, NONE, NONE, NONE, NONE),
    ("unknown", 5., 3.5, NONE, NONE, NONE),
    ("raceway", 12., NONE, NONE, NONE, NONE),
    ("busway", 7., NONE, NONE, NONE, NONE),
    ("cycleway", 5., NONE, NONE, NONE, NONE),
];

/// Measured widths of a region's roads: in town two-way and one-way, outside
/// two-way and one-way, and the ceiling of a winding road.
type Measured = (Region, &'static str, [f64; 5]);
const MEASURED: [Measured; 19] = [
    (Region::Other, "residential", [NONE, 7.7, 7., NONE, NONE]),
    (Region::Other, "living_street", [8.4, 6.5, NONE, NONE, NONE]),
    (Region::Other, "tertiary", [NONE, 8.3, NONE, NONE, 6.]),
    (Region::Other, "unclassified", [NONE, NONE, NONE, NONE, 4.5]),
    (Region::Other, "secondary", [NONE, NONE, NONE, NONE, 6.]),
    (Region::Other, "primary", [NONE, NONE, NONE, NONE, 6.5]),
    (Region::Other, "trunk", [NONE, NONE, NONE, NONE, 6.5]),
    (Region::Us, "residential", [9.5, 7.7, 7.2, NONE, NONE]),
    (Region::Us, "tertiary", [10.2, 8.6, 7., NONE, 6.]),
    (Region::Us, "unclassified", [NONE, NONE, NONE, NONE, 4.5]),
    (Region::Us, "secondary", [NONE, NONE, NONE, NONE, 6.5]),
    (Region::Us, "primary", [NONE, NONE, NONE, NONE, 7.]),
    (Region::Us, "trunk", [NONE, NONE, NONE, NONE, 7.]),
    (Region::Japan, "residential", [7., NONE, NONE, NONE, NONE]),
    (Region::Japan, "unclassified", [7.4, NONE, NONE, NONE, 4.5]),
    (Region::Japan, "tertiary", [NONE, NONE, NONE, NONE, 5.5]),
    (Region::Japan, "secondary", [NONE, NONE, NONE, NONE, 6.]),
    (Region::Japan, "primary", [NONE, NONE, NONE, NONE, 6.5]),
    (Region::Japan, "trunk", [NONE, NONE, NONE, NONE, 6.5]),
];

/// The constants of server/roads.py, from _road_rules and WIDTH_TABLE there.
pub(super) fn rules() -> &'static (WidthRules, RegionTab) {
    static RULES: OnceLock<(WidthRules, RegionTab)> = OnceLock::new();
    RULES.get_or_init(|| {
        let row = |&(name, w, ow, lw, ua, es): &Class| ClassRow {
            w,
            ow,
            lw,
            ua,
            es,
            flags: named_flags(name) | sets(name),
        };
        let rules = WidthRules {
            index: (CLASSES.iter().enumerate())
                .map(|(i, class)| (class.0.to_owned(), i))
                .collect(),
            rows: CLASSES.iter().map(row).collect(),
            other: row(&("", 5., NONE, NONE, NONE, NONE)),
            lane_w_default: 3.,
            link_shoulder: 1.75,
            link_lane: 4.8,
            link_m: vec![(1, 8.3), (2, 13.1)],
            shoulder: 3.,
            shoulder_wide: 3.,
            shoulder_wide_lanes: 3.,
            parking: PARKING,
            motorway_rural: 7.4,
            edge_strip: 1.,
            ring_lane: 5.5,
            ring_extra_lane: 4.3,
            ring_small_r: 20.,
            ring_small_per: 0.1,
            ring_small_max: 1.,
            dual_min_median: 0.6,
            dual_min_w: 3.5,
            urban_median: 1.5,
            urban_median_gap: 24.,
            urban_dual_max_w: 12.,
            ramp_deg: 1e-5,
            deck_oneway: 5.5,
            deck_tertiary: 7.,
        };
        let (r, c) = (3, CLASSES.len());
        let mut v = vec![NONE; r * c * 5];
        for (region, class, widths) in MEASURED {
            let at = (place(region) as usize * c + rules.class_of(class)) * 5;
            v[at..at + 5].copy_from_slice(&widths);
        }
        (rules, RegionTab { r, c, v })
    })
}

/// The class sets of roads.py that the shared rules read. HIGHWAYS, DUAL_CLASSES
/// and REGIONAL_CLASSES are not filled in: they read as false.
fn sets(class: &str) -> u32 {
    let parking = if parks(class) { F_PARK } else { 0 };
    parking
        | match class {
            "unclassified" => F_MTN | F_SEG | F_SENS,
            "secondary" | "tertiary" => F_MTN,
            "service" | "unknown" => F_SEG | F_SENS,
            "residential" | "living_street" => F_SENS,
            _ => 0,
        }
}

/// The order of roads.py's WIDTH_REGIONS.
pub(super) fn place(region: Region) -> i64 {
    match region {
        Region::Other => 0,
        Region::Us => 1,
        Region::Japan => 2,
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Road<'a> {
    pub class: &'a str,
    pub kind: Kind,
    pub urban: bool,
    pub oneway: bool,
    pub lanes: Option<u8>,
    pub link: bool,
}

/// Use the numeric width if within the spec kernel's limits, then the
/// already range-checked OSM width. Keep the original Values for later
/// decisions based on rule presence, even when its value was invalid.
pub fn mapped_width(values: Values) -> Option<f64> {
    values
        .width
        .filter(|v| (1.0..=40.0).contains(v))
        .or_else(|| values.osm_width.is_finite().then_some(values.osm_width))
}

/// The widest a mapped width can be and still be the carriageway's. Without a
/// lane count only links, motorways and trunks have a limit.
pub fn widest(class: &str, lanes: Option<u8>, oneway: bool, link: bool) -> Option<f64> {
    let rules = &rules().0;
    let lanes = lanes.map(i64::from);
    rules.widest(rules.class_of(class), lanes, oneway, link, PLATFORM_X)
}

pub fn lane_width(class: &str) -> f64 {
    let rules = &rules().0;
    rules.row(rules.class_of(class)).lw_or(rules.lane_w_default)
}

fn style(class: &str, oneway: bool) -> f64 {
    let rules = &rules().0;
    let row = rules.row(rules.class_of(class));
    if oneway && !row.ow.is_nan() {
        row.ow
    } else {
        row.w
    }
}

pub(super) fn parks(class: &str) -> bool {
    matches!(
        class,
        "residential" | "tertiary" | "secondary" | "unclassified" | "living_street"
    )
}

impl Road<'_> {
    fn built(self) -> bool {
        matches!(self.kind, Kind::Paved | Kind::Cobble)
    }

    fn count(self) -> Option<u8> {
        self.lanes.filter(|&k| k != 0)
    }

    /// Base formula including shoulders. The flag means the supplied
    /// width survived unchanged, preserving a raw f32 rule's type.
    pub fn carriageway_source(self, rule: Option<f64>) -> (f64, bool) {
        let rules = &rules().0;
        rules.cw(
            rules.class_of(self.class),
            self.built(),
            self.urban,
            rule,
            self.oneway,
            self.lanes.map(f64::from),
            self.link,
        )
    }

    pub fn carriageway(self, rule: Option<f64>) -> f64 {
        self.carriageway_source(rule).0
    }

    /// The untagged class default, ignoring ramp and lane inputs.
    pub fn default_width(self, region: Option<Region>) -> f64 {
        let road = Self {
            lanes: None,
            link: false,
            ..self
        };
        road.regional(None, region)
    }

    /// Spec width before Swedish and ring adjustments. None disables the
    /// regional model. Links get a fallback width even on minor classes.
    pub fn width(self, rule: Option<f64>, region: Option<Region>) -> f64 {
        if self.link {
            let lanes = self.count().unwrap_or(if self.oneway { 1 } else { 2 });
            let width = || rules().0.link_width(i64::from(lanes));
            return self.carriageway(rule.or_else(|| Some(width())));
        }
        self.regional(rule, region)
    }

    fn regional(self, rule: Option<f64>, region: Option<Region>) -> f64 {
        let (rules, table) = rules();
        region_width(
            rules,
            region.map(|_| table),
            region.map_or(0, place),
            rules.class_of(self.class),
            self.built(),
            self.urban,
            rule,
            self.oneway,
            self.lanes.map(i64::from),
            self.link,
            self.carriageway(rule),
        )
    }

    /// Assumed parking within the resolved width. Explicit European
    /// street profiles supply their own parking measurements instead.
    pub fn assumed_parking(self, width: f64, parking: bool, width_model: bool) -> f64 {
        if !self.urban || !parking {
            return 0.;
        }
        if !parks(self.class) {
            if width_model && self.class == "primary" {
                if let Some(n) = self.count() {
                    let extra = width - f64::from(n) * lane_width(self.class);
                    if extra >= PARKING - 1e-6 {
                        return extra.min(2. * PARKING);
                    }
                }
            }
            return 0.;
        }
        if !width_model {
            return if self.oneway { PARKING } else { 2. * PARKING };
        }
        let drive = self.count().map_or_else(
            || style(self.class, self.oneway),
            |n| f64::from(n) * lane_width(self.class),
        );
        (width - drive).clamp(0., 2. * PARKING)
    }

    /// For a hard-surface ring, this supersedes the street width. The
    /// caller clears the urban and median flags at the same time.
    pub fn ring(self, rule: Option<f64>, radius: Option<f64>) -> f64 {
        rule.unwrap_or(0.).max(ring_width(self.lanes, radius))
    }

    /// Width-table ceiling only. The caller evaluates the winding test,
    /// surface, lane count and mapped width before applying this limit.
    pub fn winding_cap(self, region: Region) -> Option<f64> {
        let (rules, table) = rules();
        let width = table.get(place(region), rules.class_of(self.class), 4);
        (!width.is_nan()).then_some(width)
    }
}

pub fn ring_width(lanes: Option<u8>, radius: Option<f64>) -> f64 {
    rules().0.ring_w(lanes.map(f64::from), radius)
}

/// Keep the median clear, dividing available width in proportion to
/// known lane counts. With either count missing the shares are equal.
pub fn dual_cap(gap: f64, width: f64, lanes: Option<u8>, other: Option<u8>) -> f64 {
    rules()
        .0
        .cap(gap, width, lanes.map(f64::from), other.map(f64::from))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn road(class: &str) -> Road<'_> {
        Road {
            class,
            kind: Kind::Paved,
            urban: true,
            oneway: false,
            lanes: None,
            link: false,
        }
    }

    #[test]
    fn links_and_motorways_keep_shoulders() {
        let highway = Road {
            oneway: true,
            ..road("motorway")
        };
        assert_eq!(highway.carriageway_source(Some(8.)), (13.4, false));
        assert_eq!(highway.carriageway_source(Some(14.)), (14., true));
        let ramp = Road {
            link: true,
            ..highway
        };
        assert_eq!(ramp.width(None, None), 8.3);
        assert_eq!(ramp.width(Some(4.), None), 8.3);
        assert_eq!(
            Road {
                kind: Kind::Dirt,
                ..ramp
            }
            .width(Some(4.), None),
            4.
        );
        let slip = Road {
            link: true,
            ..road("residential")
        };
        assert_eq!(slip.width(None, Some(Region::Us)), 13.1);
        assert_eq!(slip.width(Some(2.), None), 2.);
    }

    #[test]
    fn street_defaults_limit_excess_parking() {
        let street = Road {
            lanes: Some(1),
            ..road("residential")
        };
        assert_eq!(street.default_width(Some(Region::Japan)), 7.);
        assert_eq!(street.default_width(Some(Region::Us)), 9.5);
        assert_eq!(street.width(None, Some(Region::Us)), 7.6);
        let avenue = Road {
            lanes: Some(4),
            ..road("secondary")
        };
        assert_eq!(avenue.width(None, None), 13.2 + 4.6);
        assert_eq!(avenue.width(None, Some(Region::Other)), 13.2);
        assert_eq!(avenue.assumed_parking(13.2, true, true), 0.);
        assert_eq!(avenue.assumed_parking(13.2, true, false), 4.6);
        assert_eq!(avenue.winding_cap(Region::Us), Some(6.5));
    }

    #[test]
    fn ring_and_dual_limits() {
        assert_eq!(ring_width(None, Some(2.99)), 5.5);
        assert_eq!(ring_width(Some(1), Some(3.)), 6.5);
        assert_eq!(ring_width(Some(2), Some(15.)), 10.3);
        assert_eq!(road("service").ring(Some(7.), Some(5.)), 7.);
        assert_eq!(dual_cap(3., 10., None, None), 3.5);
        assert_eq!(dual_cap(6.6, 10., Some(2), Some(1)), 8.);
        assert_eq!(dual_cap(6.6, 10., Some(2), None), 6.);
    }
}
