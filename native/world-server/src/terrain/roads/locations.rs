//! Latitude and longitude rules used before resolving road specifications.
use super::levels::{Point, Ring};

// The Python server's own rules. The outline and the box are this file's.
#[rustfmt::skip]
#[path = "../../../../earthfast/src/roadnet/places.rs"]
pub(super) mod places;

/// First latitude and longitude, then the last ones.
const JAPAN: (f64, f64, f64, f64) = (24., 122.9, 45.6, 146.);

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(u8)]
pub enum Region {
    #[default]
    Other,
    Us,
    Japan,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Location {
    /// Two ASCII letters, absent outside the 50 US states and DC.
    pub state: Option<[u8; 2]>,
    pub region: Region,
    pub sweden: bool,
}

// Same coarse coastline and land borders as sweden.OUTLINE.
const SWEDEN: &[Point] = &[
    [11.25, 59.1],
    [10.95, 58.85],
    [11.0, 58.0],
    [11.7, 56.9],
    [12.25, 56.35],
    [12.66, 56.05],
    [12.82, 55.6],
    [12.75, 55.25],
    [14.5, 55.2],
    [15.9, 55.8],
    [17.0, 56.1],
    [19.6, 57.0],
    [19.6, 58.2],
    [19.2, 59.8],
    [18.0, 61.0],
    [18.0, 62.0],
    [20.0, 63.3],
    [21.7, 64.5],
    [22.4, 65.4],
    [24.14, 65.75],
    [24.15, 65.9],
    [23.65, 66.3],
    [23.7, 67.2],
    [23.4, 67.5],
    [23.65, 67.95],
    [23.0, 68.3],
    [21.0, 69.05],
    [20.55, 69.06],
    [20.1, 68.45],
    [18.1, 68.55],
    [17.9, 67.95],
    [16.4, 67.55],
    [15.4, 66.5],
    [14.5, 66.1],
    [14.55, 65.5],
    [13.7, 64.6],
    [14.1, 64.4],
    [13.2, 64.1],
    [12.2, 63.6],
    [12.1, 63.0],
    [12.25, 62.3],
    [12.3, 61.7],
    [12.85, 61.4],
    [12.6, 61.0],
    [12.2, 60.8],
    [12.6, 60.4],
    [12.5, 60.0],
    [11.85, 59.85],
    [11.7, 59.6],
    [11.8, 59.3],
];

pub fn sweden([x, y]: Point) -> bool {
    if !(10.95..=24.15).contains(&x) || !(55.2..=69.06).contains(&y) {
        return false;
    }
    places::inside(SWEDEN, [x, y])
}

/// The earlier middle vertex sets US markings and regional widths. The
/// Swedish rules read the first vertex of the first part. A road can span
/// more than one part, and the two vertices can be in different regions.
pub fn classify(points: Ring<'_>, state_at: impl FnOnce(Point) -> Option<[u8; 2]>) -> Location {
    let Some(&first) = points.first() else {
        return Location::default();
    };
    let [x, y] = points[places::width_point(points.len())];
    let state = state_at([x, y]);
    let region = if places::in_box(JAPAN, [x, y]) {
        Region::Japan
    } else if state.is_some() {
        Region::Us
    } else {
        Region::Other
    };
    Location {
        state,
        region,
        sweden: sweden(first),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_features_skip_state_lookup() {
        assert_eq!(classify(&[], |_| unreachable!()), Location::default());
    }

    #[test]
    fn even_point_count_and_separate_country_tests() {
        let ll = [[18.07, 59.33], [-122., 38.], [139., 35.], [0., 0.]];
        let got = classify(&ll, |p| {
            assert_eq!(p, ll[1]);
            Some(*b"CA")
        });
        assert_eq!(
            got,
            Location {
                state: Some(*b"CA"),
                region: Region::Us,
                sweden: true
            }
        );
        assert_eq!(classify(&ll[1..], |_| None).region, Region::Japan);
    }

    #[test]
    fn japan_box_is_inclusive_and_overrides_width_only() {
        for p in [[122.9, 24.], [146., 45.6]] {
            let got = classify(&[p], |_| Some(*b"AK"));
            assert_eq!(got.region, Region::Japan);
            assert_eq!(got.state, Some(*b"AK"));
        }
        assert!(!sweden([10.75, 59.91]));
        assert!(!sweden([f64::NAN, 59.9]));
    }
}
