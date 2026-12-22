//! Measurements for the provisional spec, before cycleway filtering.
use super::{attributes::Row, levels::Ring};

#[path = "../../../../earthfast/src/roadnet/geometry.rs"]
mod kernel;
#[path = "../../../../earthfast/src/dm/linear.rs"]
mod linear;

#[derive(Clone, Copy, Debug)]
pub struct Measurements {
    /// NaN when fewer than two coordinates are present.
    pub length: f64,
    /// None for non-rings and failed fits.
    pub radius: Option<f64>,
}

/// Length in metres over the full coordinate range of one feature.
pub fn length(points: Ring<'_>) -> f64 {
    kernel::length(points.len(), |i| points[i])
}

/// Fitted roundabout radius in metres, given a single ring.
pub fn ring_radius(points: Ring<'_>) -> Option<f64> {
    kernel::radius(points.len(), |i| points[i])
}

/// Pass all contiguous coordinates for one feature and the number from
/// the first ring of its first part (zero if absent). The spec uses the
/// full span for length, but only that first ring for roundabout fitting.
pub fn measure(
    row: Row,
    points: Ring<'_>,
    first_ring_len: usize,
    roundabouts: bool,
) -> Result<Measurements, &'static str> {
    let first = points
        .get(..first_ring_len)
        .ok_or("road ring exceeds feature span")?;
    let radius = if roundabouts && row.ring && row.eligible_pre {
        ring_radius(first)
    } else {
        None
    };
    Ok(Measurements {
        length: length(points),
        radius,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row() -> Row {
        Row {
            class: 0,
            unbuilt: false,
            road: true,
            eligible_pre: true,
            eligible: false,
            ring: true,
            good: false,
            sides: -1,
        }
    }

    #[test]
    fn sparse_points_and_first_latitude() {
        assert!(length(&[]).is_nan());
        assert!(length(&[[0., 0.]]).is_nan());
        assert_eq!(length(&[[1., 0.], [1., 0.]]), 0.);
        assert_eq!(length(&[[0., 0.], [0., 60.], [1., 60.]]), 61. * 111320.);
    }

    #[test]
    fn length_includes_parts_and_only_first_ring_sets_radius() {
        let x = 13. / 111320.;
        let y = 13. / 110540.;
        let p = [[x, 0.], [0., y], [-x, 0.], [0., -y], [x, 0.], [1., 0.]];
        let got = measure(row(), &p, 5, true).unwrap();
        assert!((got.radius.unwrap() - 13.).abs() < 1e-12);
        assert!(got.length > 111320.);
        assert_eq!(ring_radius(&p), None);
        assert_eq!(measure(row(), &p, 5, false).unwrap().radius, None);
        for r in [
            Row {
                eligible_pre: false,
                ..row()
            },
            Row {
                ring: false,
                ..row()
            },
        ] {
            assert_eq!(measure(r, &p, 5, true).unwrap().radius, None);
        }
        assert!(measure(row(), &p, 7, true).is_err());
    }

    #[test]
    fn rank_deficiency_uses_minimum_norm_fit() {
        let a = [0., 0.];
        let b = [20. / 111320., 0.];
        assert_eq!(ring_radius(&[a, b, a, b]), None);
        assert!((ring_radius(&[a, b, a, b, a]).unwrap() - 10.).abs() < 1e-12);
        assert_eq!(ring_radius(&[a; 7]), None);
        assert_eq!(ring_radius(&[[f64::NAN, 0.]; 6]), None);
    }
}
