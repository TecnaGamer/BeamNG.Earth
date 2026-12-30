//! parking.clear_ways: the parked cars of car parks that would stand in a road's path. A mapped lot's rows are laid
//! over its whole outline and only public roads were kept clear, so cars stood in the middle of the service roads
//! through it (Perth, GitHub #576).
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type P2 = (f64, f64);

/// The distance in plan between segment a-b and the box round the origin with half sizes h, axis-aligned.
fn gap(a: P2, b: P2, h: P2) -> f64 {
    // (clipped against the box: any part inside is no distance)
    let d = (b.0 - a.0, b.1 - a.1);
    let (mut t0, mut t1) = (0.0f64, 1.0f64);
    let mut inside = true;
    for (p, d, h) in [(a.0, d.0, h.0), (a.1, d.1, h.1)] {
        if d.abs() < 1e-12 {
            inside &= p.abs() <= h;
        } else {
            let (u, v) = ((-h - p) / d, (h - p) / d);
            t0 = t0.max(u.min(v));
            t1 = t1.min(u.max(v));
        }
    }
    if inside && t0 <= t1 {
        return 0.;
    }
    // else the least of the ends to the box and the box's corners to the segment
    let to_box = |p: P2| {
        let (x, y) = ((p.0.abs() - h.0).max(0.), (p.1.abs() - h.1).max(0.));
        (x * x + y * y).sqrt()
    };
    let len2 = (d.0 * d.0 + d.1 * d.1).max(1e-12);
    let to_line = |c: P2| {
        let t = (((c.0 - a.0) * d.0 + (c.1 - a.1) * d.1) / len2).clamp(0., 1.);
        let (x, y) = (a.0 + d.0 * t - c.0, a.1 + d.1 * t - c.1);
        (x * x + y * y).sqrt()
    };
    [(h.0, h.1), (h.0, -h.1), (-h.0, h.1), (-h.0, -h.1)]
        .into_iter()
        .map(to_line)
        .fold(to_box(a).min(to_box(b)), f64::min)
}

/// Per car (x, y, z, cos, sin of its heading): does its body come within `path` of a line at its own level? points:
/// the lines' vertices one after another, line i from offsets[i] to offsets[i + 1].
fn blocking(
    cars: &[[f64; 5]],
    points: &[[f64; 3]],
    offsets: &[usize],
    half: P2,
    path: f64,
    level: f64,
) -> Vec<bool> {
    let reach = (half.0 * half.0 + half.1 * half.1).sqrt() + path;
    let mut out = vec![false; cars.len()];
    for w in offsets.windows(2) {
        for s in points[w[0]..w[1]].windows(2) {
            let (a, b) = (s[0], s[1]);
            let (lo, hi) = (
                (a[0].min(b[0]) - reach, a[1].min(b[1]) - reach),
                (a[0].max(b[0]) + reach, a[1].max(b[1]) + reach),
            );
            for (c, hit) in cars.iter().zip(&mut out) {
                if *hit || c[0] < lo.0 || c[0] > hi.0 || c[1] < lo.1 || c[1] > hi.1 {
                    continue;
                }
                let d = (b[0] - a[0], b[1] - a[1]);
                let t = (((c[0] - a[0]) * d.0 + (c[1] - a[1]) * d.1)
                    / (d.0 * d.0 + d.1 * d.1).max(1e-12))
                .clamp(0., 1.);
                if (a[2] + (b[2] - a[2]) * t - c[2]).abs() > level {
                    continue;
                }
                let turn = |p: [f64; 3]| {
                    let (x, y) = (p[0] - c[0], p[1] - c[1]);
                    (x * c[3] + y * c[4], y * c[3] - x * c[4])
                };
                *hit = gap(turn(a), turn(b), half) < path;
            }
        }
    }
    out
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn parked_in_way<'py>(
    py: Python<'py>,
    cars: PyReadonlyArray2<'py, f64>,
    points: PyReadonlyArray2<'py, f64>,
    offsets: PyReadonlyArray1<'py, i64>,
    half_length: f64,
    half_width: f64,
    path: f64,
    level: f64,
) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (c, p) = (cars.as_array(), points.as_array());
    if c.ncols() != 5 || p.ncols() != 3 {
        return Err(PyValueError::new_err("cars (n, 5) and points (m, 3)"));
    }
    let offsets: Vec<_> = offsets
        .as_array()
        .iter()
        .map(|&v| usize::try_from(v).unwrap_or(usize::MAX))
        .collect();
    if offsets.windows(2).any(|w| w[0] > w[1]) || offsets.last().is_some_and(|&n| n > p.nrows()) {
        return Err(PyValueError::new_err("line offsets outside the points"));
    }
    let cars: Vec<_> = c
        .outer_iter()
        .map(|r| [r[0], r[1], r[2], r[3], r[4]])
        .collect();
    let points: Vec<_> = p.outer_iter().map(|r| [r[0], r[1], r[2]]).collect();
    Ok(blocking(
        &cars,
        &points,
        &offsets,
        (half_length, half_width),
        path,
        level,
    )
    .into_pyarray(py))
}
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(parked_in_way, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    const CAR: P2 = (2.4, 0.95);
    fn test(cars: &[[f64; 5]]) -> Vec<bool> {
        let road = [[-50., 0., 10.], [50., 0., 10.]];
        blocking(cars, &road, &[0, 2], CAR, 1.3, 1.5)
    }
    #[test]
    fn a_car_in_the_path_goes_and_one_beside_it_stays() {
        assert_eq!(
            test(&[
                [0., 0., 10., 1., 0.],
                [0., 2.2, 10., 1., 0.],
                [0., 2.3, 10., 1., 0.],
                [0., 3.6, 10., 0., 1.],
                [0., 3.8, 10., 0., 1.],
            ]),
            [true, true, false, true, false]
        );
    }
    #[test]
    fn a_car_past_the_roads_end_or_on_another_level_stays() {
        assert_eq!(
            test(&[
                [54., 0., 10., 1., 0.],
                [0., 0., 13., 1., 0.],
                [53., 0., 10., 1., 0.]
            ]),
            [false, false, true]
        );
    }
    #[test]
    fn the_gap_is_zero_where_a_line_runs_through_the_box() {
        assert_eq!(gap((-9., 0.5), (9., 0.5), CAR), 0.);
        assert!((gap((-9., 2.95), (9., 2.95), CAR) - 2.).abs() < 1e-12);
        assert!((gap((5.4, 0.), (9., 0.), CAR) - 3.).abs() < 1e-12);
    }
}
