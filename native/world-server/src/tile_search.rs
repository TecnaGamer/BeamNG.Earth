//! Stable geographic cells for repeated tile searches across a moving anchor.
use crate::{dm::Dm, geotiles::Frame};

#[derive(Debug, PartialEq)]
pub struct SnappedSearch {
    pub latitude: f64,
    pub longitude: f64,
    pub radius: f64,
}

fn snap(value: f64, step: f64) -> f64 {
    // Python round without ndigits returns an integer, including +0 at -0.5.
    let units = (value / step).round_ties_even();
    if units == 0.0 {
        0.0
    } else {
        units * step
    }
}

impl SnappedSearch {
    /// Project to the ellipsoid before snapping. Longitude spacing depends on
    /// the snapped row so every point in the cell shares the same cache key.
    pub fn new(frame: &Frame, x: f64, y: f64, radius: f64, spacing: f64) -> Option<Self> {
        let (lat, lon) = frame.world_to_latlon(x, y);
        let step = spacing / 111_320.0;
        let latitude = snap(lat, step);
        let longitude = snap(lon, step / latitude.to_radians().dcos().max(0.05));
        if !latitude.is_finite() || !longitude.is_finite() {
            return None;
        }
        Some(Self {
            latitude,
            longitude,
            // Half the diagonal, rounded up to include the furthest corner.
            radius: radius + spacing * 0.7072,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn half_cells_choose_the_even_neighbour() {
        assert_eq!(snap(-0.5, 1.0).to_bits(), 0);
        assert_eq!(snap(-1.5, 1.0), -2.0);
        assert_eq!(snap(2.5, 1.0), 2.0);
        assert_eq!(snap(3.5, 1.0), 4.0);
    }

    #[test]
    fn snap_covers_a_whole_cell() {
        let frame = Frame::new(0., 0.);
        let a = SnappedSearch::new(&frame, -7., 7., 100., 16.).unwrap();
        assert_eq!(a.latitude, 0.);
        assert_eq!(a.longitude.to_bits(), 0);
        assert_eq!(a.radius, 100. + 16. * 0.7072);
        assert_eq!(Some(a), SnappedSearch::new(&frame, 7., -7., 100., 16.));
        assert!(SnappedSearch::new(&frame, f64::NAN, 0., 0., 16.).is_none());
    }
}
