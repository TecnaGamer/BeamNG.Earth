//! vegetation._seat_steep: a tree or bush on a steep edge stood on the exact ground, while the terrain under it is drawn
//! in squares of 2 m: where the ground bends down inside such a square (a rock face's top, a cutting's edge) the drawn
//! ground cuts the corner and the tree hung over it, by up to 5.6 m in a Swiss gorge. A geotile's trees are the same for
//! every anchor, and so do not know where the squares lie: the ground is asked for a square's length round each, and the
//! tree stands at the lowest height the squares can have there. On an even slope that is the ground itself.
use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// The probes round a point, in units of half a square: its corners round the point, then its edges' middles.
const CORNERS: [(f64, f64); 4] = [(1., 1.), (1., -1.), (-1., 1.), (-1., -1.)];
const SIDES: [(f64, f64); 4] = [(1., 0.), (-1., 0.), (0., 1.), (0., -1.)];

/// The probes of n points, point after point.
fn probes(e: &[f64], n: &[f64], half: f64, sides: bool) -> Vec<f64> {
    let at = if sides { SIDES } else { CORNERS };
    let mut out = Vec::with_capacity(e.len() * 8);
    for (e, n) in e.iter().zip(n) {
        for (a, b) in at {
            out.extend([e + a * half, n + b * half]);
        }
    }
    out
}

/// The points whose corner heights (4 a point) differ by more than step.
fn steep(corners: &[f64], step: f64) -> Vec<i64> {
    let range = |c: &[f64]| {
        c.iter().fold(f64::MIN, |a, b| a.max(*b)) - c.iter().fold(f64::MAX, |a, b| a.min(*b))
    };
    let far = |(k, c): (usize, &[f64])| (range(c) > step).then_some(k as i64);
    corners
        .chunks_exact(4)
        .enumerate()
        .filter_map(far)
        .collect()
}

/// The least of z and the heights the drawn ground has at the point when it is a square's middle or on one's side. A
/// height that is not a number changes nothing.
fn seat(z: f64, c: &[f64], s: &[f64]) -> f64 {
    let middle = (c[0] + c[1] + c[2] + c[3]) / 4.;
    [middle, (s[0] + s[1]) / 2., (s[2] + s[3]) / 2.]
        .into_iter()
        .filter(|v| v.is_finite())
        .fold(z, f64::min)
}

/// (4 n, 2) points round each (e, n), half m off either way: a square's corners, or (sides) the middles of its sides.
#[pyfunction]
fn veg_seat_probes<'py>(
    py: Python<'py>,
    e: PyReadonlyArray1<f64>,
    n: PyReadonlyArray1<f64>,
    half: f64,
    sides: bool,
) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (e, n) = (e.as_slice()?, n.as_slice()?);
    if e.len() != n.len() {
        return Err(PyValueError::new_err("as many e as n"));
    }
    let out = numpy::ndarray::Array2::from_shape_vec((e.len() * 4, 2), probes(e, n, half, sides))
        .map_err(|x| PyValueError::new_err(x.to_string()))?;
    Ok(out.into_pyarray(py))
}

/// The indices of the points whose four corner heights differ by more than step m.
#[pyfunction]
fn veg_seat_steep<'py>(
    py: Python<'py>,
    corners: PyReadonlyArray1<f64>,
    step: f64,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    Ok(steep(corners.as_slice()?, step).into_pyarray(py))
}

/// The heights z of the points at index k lowered to what the drawn squares can have there; corners: 4 heights of every
/// point, sides: 4 of each of k.
#[pyfunction]
fn veg_seat<'py>(
    py: Python<'py>,
    z: PyReadonlyArray1<f64>,
    k: PyReadonlyArray1<i64>,
    corners: PyReadonlyArray1<f64>,
    sides: PyReadonlyArray1<f64>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (mut z, k) = (z.as_slice()?.to_vec(), k.as_slice()?);
    let (corners, sides) = (corners.as_slice()?, sides.as_slice()?);
    if corners.len() != z.len() * 4 || sides.len() != k.len() * 4 {
        return Err(PyValueError::new_err(
            "four corners a point, four sides an index",
        ));
    }
    for (i, s) in k.iter().zip(sides.chunks_exact(4)) {
        let at = usize::try_from(*i).ok().filter(|i| *i < z.len());
        let i = at.ok_or_else(|| PyValueError::new_err("an index outside the points"))?;
        z[i] = seat(z[i], &corners[i * 4..i * 4 + 4], s);
    }
    Ok(z.into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(veg_seat_probes, m)?)?;
    m.add_function(wrap_pyfunction!(veg_seat_steep, m)?)?;
    m.add_function(wrap_pyfunction!(veg_seat, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(ground: impl Fn(f64, f64) -> f64, e: f64) -> (Vec<i64>, f64) {
        let h = |sides| -> Vec<f64> {
            probes(&[e], &[0.], 1., sides)
                .chunks(2)
                .map(|p| ground(p[0], p[1]))
                .collect()
        };
        (
            steep(&h(false), 0.6),
            seat(ground(e, 0.), &h(false), &h(true)),
        )
    }

    #[test]
    fn an_even_slope_keeps_its_trees() {
        let (k, z) = at(|e, n| e + 0.5 * n, 3.);
        assert_eq!(k, [0]);
        assert!((z - 3.).abs() < 1e-12);
    }

    #[test]
    fn a_tree_at_the_top_of_a_face_comes_down() {
        let (k, z) = at(|e, _| if e > 0.5 { 0. } else { 6. }, 0.);
        assert_eq!(k, [0]);
        assert_eq!(z, 3.);
    }

    #[test]
    fn at_the_foot_of_a_face_and_on_flat_ground_nothing_moves() {
        assert_eq!(at(|e, _| if e > 0.5 { 6. } else { 0. }, 0.).1, 0.);
        assert!(at(|_, _| 5., 0.).0.is_empty());
        assert_eq!(seat(1., &[f64::NAN; 4], &[f64::NAN; 4]), 1.);
    }
}
