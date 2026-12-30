//! Start on the nearest public ground road. The caller supplies road pieces in cell order.
//! This search retains only numbers between pieces, never a map cell or an array view.
use crate::dm::{interp1, Dm};
use numpy::{
    ndarray::{ArrayView2, Ix2},
    PyReadonlyArrayDyn,
};
use pyo3::prelude::*;

const METRES: f64 = 111_320.;

#[pyfunction]
fn random_town_offset(lat: f64, lon: f64, range: f64, draw: f64, bearing: f64) -> (f64, f64) {
    // Square root makes the sample uniform over the disc.
    let r = range * draw.sqrt();
    let a = 2. * std::f64::consts::PI * bearing;
    (
        lat + r * a.dsin() / METRES,
        lon + r * a.dcos() / (METRES * lat.to_radians().dcos().max(0.05)),
    )
}

#[pyclass]
struct RandomRoadSearch {
    lat: f64,
    lon: f64,
    cos: f64,
    radius: f64,
    clearance: f64,
    best: Option<f64>,
}

#[pymethods]
impl RandomRoadSearch {
    #[new]
    fn new(lat: f64, lon: f64, radius: f64, clearance: f64) -> Self {
        Self {
            lat,
            lon,
            cos: lat.to_radians().dcos(),
            radius,
            clearance,
            best: None,
        }
    }

    fn bounds(&self) -> (f64, f64, f64, f64) {
        let dy = self.radius / METRES;
        let dx = self.radius / (METRES * self.cos.max(0.05));
        (self.lat - dy, self.lon - dx, self.lat + dy, self.lon + dx)
    }

    /// Return a new start only when this road improves on the previous winner.
    /// A ring of fewer than two points is no road, whatever its shape: an empty list is a 1-D array.
    fn consider(&mut self, ring: PyReadonlyArrayDyn<'_, f64>) -> PyResult<Option<(f64, f64)>> {
        let points = ring.as_array();
        if points.shape().first().is_some_and(|&n| n < 2) {
            return Ok(None);
        }
        match points.into_dimensionality::<Ix2>() {
            Ok(points) if points.ncols() >= 2 => Ok(self.road(points)),
            _ => Err(pyo3::exceptions::PyValueError::new_err(
                "expected longitude and latitude",
            )),
        }
    }
}

impl RandomRoadSearch {
    fn road(&mut self, ring: ArrayView2<'_, f64>) -> Option<(f64, f64)> {
        let n = ring.nrows();
        if n < 2 {
            return None;
        }
        let point = |i: usize| {
            (
                (ring[[i, 0]] - self.lon) * METRES * self.cos,
                (ring[[i, 1]] - self.lat) * METRES,
            )
        };
        let (mut x, mut y) = point(0);
        let mut nearest = f64::INFINITY;
        let mut along = 0.;
        let mut length = 0.;
        for i in 1..n {
            let (u, v) = point(i);
            let (dx, dy) = (u - x, v - y);
            let total = length + dx.dhypot(dy);
            let l2 = (dx * dx + dy * dy).max(1e-12);
            let t = (((0. - x) * dx + (0. - y) * dy) / l2).clamp(0., 1.);
            let d = (x + t * dx).dhypot(y + t * dy);
            // numpy argmin selects the first tie and the first NaN. Use the rounded
            // difference of consecutive cumulative lengths, not the segment length.
            if i == 1 || (!nearest.is_nan() && (d < nearest || d.is_nan())) {
                nearest = d;
                along = length + t * (total - length);
            }
            (x, y, length) = (u, v, total);
        }
        // Rank by the projected distance before moving the start away from junctions.
        if nearest > self.radius || self.best.is_some_and(|d| nearest >= d) {
            return None;
        }
        if length > 2. * self.clearance {
            along = along.clamp(self.clearance, length - self.clearance);
        }
        // Clearance can move the start across several segments. Find the same
        // bracket as interp1, passing repeated knots until the last equal one.
        // Only this bracket is needed, even on a very long road.
        let (mut x, mut y) = point(0);
        let mut start = 0.;
        for i in 1..n {
            let (u, v) = point(i);
            let end = start + (u - x).dhypot(v - y);
            if along < end || i == n - 1 {
                let arc = [start, end];
                let east = interp1(along, &arc, &[x, u]);
                let north = interp1(along, &arc, &[y, v]);
                self.best = Some(nearest);
                return Some((
                    self.lat + north / METRES,
                    self.lon + east / (METRES * self.cos),
                ));
            }
            (x, y, start) = (u, v, end);
        }
        None
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RANDOM_ROAD_ABI", 1)?;
    m.add_class::<RandomRoadSearch>()?;
    m.add_function(wrap_pyfunction!(random_town_offset, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::arr2;
    #[test]
    fn rank_before_clearance_and_keep_first_tie() {
        let a = arr2(&[[0., 0.], [0.001, 0.]]);
        let b = arr2(&[[0., 0.], [-0.001, 0.]]);
        let mut search = RandomRoadSearch::new(0., 0., 0., 25.);
        assert_eq!(search.road(a.view()), Some((0., 25. / METRES)));
        assert_eq!(search.road(b.view()), None);
    }
    #[test]
    fn repeated_endpoint_and_short_road() {
        let a = arr2(&[[0., 0.], [0., 0.], [0.0001, 0.]]);
        let mut search = RandomRoadSearch::new(0., 0., 100., 25.);
        assert_eq!(search.road(a.view()), Some((0., 0.)));
        assert_eq!(search.road(a.slice(numpy::ndarray::s![..1, ..])), None);
    }
    #[test]
    fn polar_window_and_draw() {
        let search = RandomRoadSearch::new(89., 0., 100., 25.);
        assert_eq!(search.bounds().3, 100. / (METRES * 0.05));
        assert_eq!(
            random_town_offset(89., 0., 4000., 0.25, 0.),
            (89., 2000. / (METRES * 0.05))
        );
    }
}
