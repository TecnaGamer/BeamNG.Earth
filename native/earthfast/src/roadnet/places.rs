//! Where a road is, for its rules. No Python and no NumPy in here: the native server compiles this same file
//! (world-server's terrain/roads/locations.rs).

/// Whether a point is in a closed outline: edges (a[i], a[(i + 1) % m]) crossed to the point's right, an odd count. The
/// intercept is a.x + (y - a.y) * (b.x - a.x) / (b.y - a.y), and a NaN one never counts.
pub fn inside(outline: &[[f64; 2]], [x, y]: [f64; 2]) -> bool {
    let Some(&last) = outline.last() else { return false };
    let mut odd = false;
    let mut a = last;
    for &b in outline {
        odd ^= (a[1] > y) != (b[1] > y) && x < a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]);
        a = b;
    }
    odd
}

/// Which of its points says in which region a road is, for the widths: the earlier one of two in the middle.
pub fn width_point(points: usize) -> usize {
    points.saturating_sub(1) / 2
}

/// roads' box round Japan (lat0, lon0, lat1, lon1), bounds included.
pub fn in_box((lat0, lon0, lat1, lon1): (f64, f64, f64, f64), [lon, lat]: [f64; 2]) -> bool {
    lat >= lat0 && lat <= lat1 && lon >= lon0 && lon <= lon1
}

/// europewalks.country_for's quick test: south of 25 N and between 168 W and 33 W is no supported territory (the
/// eastern end of Russia is past it).
pub fn maybe_europe([lon, lat]: [f64; 2]) -> bool {
    !(lat < 25.0 || (-168.0 < lon && lon < -33.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_outline_holds_what_an_odd_count_of_edges_is_right_of() {
        let square = [[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]];
        assert!(inside(&square, [1.0, 1.0]) && inside(&square, [0.0, 0.0]));
        assert!(!inside(&square, [2.0, 1.0]) && !inside(&square, [3.0, 1.0]) && !inside(&square, [f64::NAN, 1.0]));
        assert!(!inside(&[], [0.0, 0.0]) && !inside(&square[..1], [0.0, 0.0]));
    }

    #[test]
    fn the_earlier_of_two_middle_points() {
        assert_eq!([0, 1, 2, 3, 4].map(width_point), [0, 0, 0, 1, 1]);
    }
}
