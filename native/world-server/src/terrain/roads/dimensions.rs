//! Carriageway dimensions before street layout and wall clearance. Inputs
//! use the resolved lane count and the surface after regional corrections.
use super::{locations::Region, surfaces::Kind, widths::Values};

pub(super) const PARKING: f64 = 2.3;
const LINK_LANE: f64 = 4.8;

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

pub fn lane_width(class: &str) -> f64 {
    match class {
        "motorway" => 4.,
        "trunk" => 3.8,
        "primary" | "secondary" => 3.3,
        "tertiary" => 3.1,
        _ => 3.,
    }
}

fn style(class: &str, oneway: bool) -> f64 {
    match class {
        "motorway" => 11.,
        "trunk" => 9.,
        "primary" | "secondary" if oneway => 6.5,
        "primary" => 8.,
        "secondary" => 7.5,
        "tertiary" if oneway => 4.,
        "tertiary" => 6.5,
        "residential" | "living_street" | "unclassified" | "service" | "unknown" if oneway => 3.5,
        "residential" => 6.,
        "unclassified" => 5.5,
        "service" => 4.,
        "track" => 3.5,
        "raceway" => 12.,
        "busway" => 7.,
        _ => 5.,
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

    fn highway(self) -> bool {
        matches!(self.class, "motorway" | "trunk")
    }

    fn count(self) -> Option<u8> {
        self.lanes.filter(|&k| k != 0)
    }

    fn link_count(self) -> u8 {
        self.count().unwrap_or(if self.oneway { 1 } else { 2 })
    }

    fn link_width(self) -> f64 {
        match self.link_count() {
            1 => 8.3,
            n => 13.1 + f64::from(n - 2) * LINK_LANE,
        }
    }

    /// Base formula including shoulders. The flag means the supplied
    /// width survived unchanged, preserving a raw f32 rule's type.
    pub fn carriageway_source(self, rule: Option<f64>) -> (f64, bool) {
        let built = self.built();
        let minimum = if built && self.link && self.highway() {
            Some(f64::from(self.link_count()) * LINK_LANE + 2. * 1.75)
        } else if built && self.class == "motorway" && self.oneway {
            Some(f64::from(self.count().unwrap_or(2)) * 4. + 2. * 3.)
        } else {
            None
        };
        match (rule, minimum) {
            (Some(w), Some(m)) if m > w => return (m, false),
            (Some(w), _) => return (w, true),
            (None, Some(m)) => return (m, false),
            (None, None) => {}
        }
        // Explicit zero suppresses the highway default in the class
        // formula. A through road with no count assumes two lanes.
        let count = self
            .lanes
            .or_else(|| self.highway().then_some(2))
            .filter(|&k| k != 0);
        let drive = count.map_or_else(
            || style(self.class, self.oneway),
            |n| f64::from(n) * lane_width(self.class),
        );
        let w = if !built {
            drive
        } else if self.urban {
            if self.class == "trunk" && !self.oneway && count.is_none() {
                13.2
            } else if parks(self.class) {
                drive + if self.oneway { PARKING } else { 2. * PARKING }
            } else {
                drive
            }
        } else {
            let strip = match self.class {
                "service" | "tertiary" | "unclassified" => 0.,
                "secondary" => 0.25,
                _ => 1.,
            };
            drive + 2. * strip
        };
        (w, false)
    }

    pub fn carriageway(self, rule: Option<f64>) -> f64 {
        self.carriageway_source(rule).0
    }

    /// Only the populated cells of the measured width table. The
    /// remaining class and region combinations use the base formula.
    fn measured(self, region: Region) -> Option<f64> {
        use Region::*;
        let width = match (region, self.class, self.urban, self.oneway) {
            (Other | Us, "residential", true, true) => 7.7,
            (Other, "residential", false, false) => 7.,
            (Other, "living_street", true, false) => 8.4,
            (Other, "living_street", true, true) => 6.5,
            (Other, "tertiary", true, true) => 8.3,
            (Us, "residential", true, false) => 9.5,
            (Us, "residential", false, false) => 7.2,
            (Us, "tertiary", true, false) => 10.2,
            (Us, "tertiary", true, true) => 8.6,
            (Us, "tertiary", false, false) => 7.,
            (Japan, "residential", true, false) => 7.,
            (Japan, "unclassified", true, false) => 7.4,
            _ => return None,
        };
        Some(width)
    }

    /// The untagged class default, ignoring ramp and lane inputs.
    pub fn default_width(self, region: Option<Region>) -> f64 {
        region
            .filter(|_| self.built())
            .and_then(|r| self.measured(r))
            .unwrap_or_else(|| {
                Self {
                    lanes: None,
                    link: false,
                    ..self
                }
                .carriageway(None)
            })
    }

    /// Spec width before Swedish and ring adjustments. None disables the
    /// regional model. Links get a fallback width even on minor classes.
    pub fn width(self, rule: Option<f64>, region: Option<Region>) -> f64 {
        if self.link {
            return self.carriageway(rule.or_else(|| Some(self.link_width())));
        }
        let Some(region) = region.filter(|_| rule.is_none() && self.built() && !self.highway())
        else {
            return self.carriageway(rule);
        };
        match self.count() {
            None => self.default_width(Some(region)),
            Some(n) if self.urban && parks(self.class) => {
                let drive = f64::from(n) * lane_width(self.class);
                self.default_width(Some(region))
                    .clamp(drive, drive + 2. * PARKING)
            }
            _ => self.carriageway(None),
        }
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
        use Region::*;
        Some(match (self.class, region) {
            ("unclassified", _) => 4.5,
            ("tertiary", Japan) => 5.5,
            ("secondary", Us) => 6.5,
            ("tertiary" | "secondary", _) => 6.,
            ("primary" | "trunk", Us) => 7.,
            ("primary" | "trunk", _) => 6.5,
            _ => return None,
        })
    }
}

pub fn ring_width(lanes: Option<u8>, radius: Option<f64>) -> f64 {
    let mut width = 5.5 + 4.3 * f64::from(lanes.unwrap_or(1).saturating_sub(1));
    if let Some(r) = radius.filter(|r| (3.0..20.0).contains(r)) {
        width += (0.1 * (20. - r)).min(1.);
    }
    width
}

/// Keep the median clear, dividing available width in proportion to
/// known lane counts. With either count missing the shares are equal.
pub fn dual_cap(gap: f64, width: f64, lanes: Option<u8>, other: Option<u8>) -> f64 {
    let share = match (lanes, other) {
        (Some(a), Some(b)) if a > 0 && b > 0 => f64::from(a) / (f64::from(a) + f64::from(b)),
        _ => 0.5,
    };
    let room = 2. * (gap - 0.6) * share;
    // Preserve the argument order of the two comparisons for NaN.
    let cap = if room < 3.5 { 3.5 } else { room };
    if cap < width {
        cap
    } else {
        width
    }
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
        assert_eq!(highway.carriageway_source(Some(8.)), (14., false));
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
