//! Map cells needed before measuring a road against building walls.
use super::levels::np_sum as pairwise;
#[path = "../../../../earthfast/src/roadwalls/near.rs"]
mod near;
pub use near::near_cells_with;

/// Return zoom-14 cells sorted as textual map keys. The first cell
/// supplies the common frame. None means no usable coordinate sequence.
pub fn near_cells(points: &[[f64; 2]]) -> Option<Vec<(i64, i64)>> {
    const STEP: f64 = 200.;
    const NEAR: f64 = 25. + 10.; // Wall ray reach plus the margin.
    near_cells_with(points, STEP, (NEAR + STEP / 2.) / 111320., 14)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn longitude_wrap_and_latitude_clamp() {
        let expected = vec![(0, 8191), (0, 8192), (16383, 8191), (16383, 8192)];
        for lon in [-180., 180., 540.] {
            assert_eq!(near_cells(&[[lon, 0.]]).unwrap(), expected);
        }
        assert_eq!(
            near_cells_with(&[[0., 90.]], 200., 0., 14),
            Some(vec![(8192, 0)])
        );
        assert_eq!(
            near_cells_with(&[[0., -90.]], 200., 0., 14),
            Some(vec![(8192, 16383)])
        );
    }

    #[test]
    fn sampled_cells_sort_as_decimal_paths() {
        let points = [[-151.875, 0.], [50.625, 0.]];
        let got = near_cells_with(&points, 500000., 0., 4).unwrap();
        assert_eq!(
            got,
            vec![
                (1, 8),
                (10, 8),
                (2, 8),
                (3, 8),
                (4, 8),
                (5, 8),
                (6, 8),
                (7, 8),
                (8, 8),
                (9, 8)
            ]
        );
        assert_eq!(near_cells_with(&points, 500000., 0., 0), Some(vec![(0, 0)]));
    }

    #[test]
    fn repeated_points_and_invalid_geometry() {
        let p = [12.34, 56.78];
        assert_eq!(near_cells(&[p; 3]), near_cells(&[p]));
        assert!(near_cells(&[]).is_none());
        assert!(near_cells(&[[0., f64::NAN]]).is_none());
        assert!(near_cells_with(&[p], 0., 0., 14).is_none());
        assert!(near_cells_with(&[p], 100., 0., 31).is_none());
        assert!(near_cells_with(&[p], 200., 1., 14).is_none());
    }
}
