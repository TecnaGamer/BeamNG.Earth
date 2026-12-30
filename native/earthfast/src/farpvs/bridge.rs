//! NumPy storage and result conversion for the shared visibility tracer.
use super::prepare::core::{
    rays::{self, Bitmap, Rules, ViewError},
    Ring,
};
use numpy::{ndarray::Array3, IntoPyArray, PyArray3, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
};
use std::borrow::Cow;

type Pair<'py> = (
    PyReadonlyArray2<'py, f32>,
    PyReadonlyArray2<'py, f32>,
    f64,
    f64,
    f64,
);
type Images<'py> = Vec<Bound<'py, PyArray3<u8>>>;

// The production planes are already row-major. Copy only inputs that need
// repacking, preserving logical order for negative strides and transposes.
fn plane<'a>(a: &'a PyReadonlyArray2<'_, f32>) -> PyResult<Cow<'a, [f32]>> {
    Ok(if a.is_c_contiguous() {
        Cow::Borrowed(a.as_slice()?)
    } else {
        Cow::Owned(a.as_array().iter().copied().collect())
    })
}

fn with_rings<T>(pairs: &[Pair<'_>], work: impl FnOnce(&[Ring<'_>]) -> PyResult<T>) -> PyResult<T> {
    let mut planes = Vec::with_capacity(pairs.len());
    for (lo, hi, _, _, cell) in pairs {
        let n = lo.shape()[0];
        if lo.shape() != [n, n] || hi.shape() != [n, n] || *cell <= 0. || cell.is_nan() {
            return Err(PyValueError::new_err(
                "far_pvs: square lo / hi rasters of the same size and a cell > 0",
            ));
        }
        planes.push((plane(lo)?, plane(hi)?));
    }
    let rings: Vec<_> = pairs
        .iter()
        .zip(&planes)
        .map(|((a, _, x0, y0, cell), (lo, hi))| Ring {
            lo,
            hi,
            x0: *x0,
            y0: *y0,
            cell: *cell,
            n: a.shape()[0],
        })
        .collect();
    work(&rings)
}

fn validate(n: usize, rules: Rules) -> PyResult<()> {
    if n == 0 || rules.gran == 0 || rules.azimuths == 0 {
        return Err(PyValueError::new_err(
            "far_pvs: rings, gran > 0 and azimuths > 0",
        ));
    }
    Ok(())
}
fn images<'py>(py: Python<'py>, n: usize, results: Option<Vec<Bitmap>>) -> PyResult<Images<'py>> {
    let invalid = || PyValueError::new_err("far_pvs: invalid bitmap size");
    results
        .ok_or_else(invalid)?
        .into_iter()
        .map(|b| {
            let a =
                Array3::from_shape_vec((n, b.height, b.width), b.data).map_err(|_| invalid())?;
            Ok(a.into_pyarray(py))
        })
        .collect()
}

/// The visibility of every ring's cells in blocks of `gran` cells (one byte a block, 1: some cell of it seen) from each
/// of the viewpoints views (k, 3: x, y, eye height above sea level): per ring a (k, blocks, blocks) array. For each
/// viewpoint `azimuths` rays, each marched through the rings in order (ring r while the ray is surely inside it, then
/// the next; steps of the ring's cell), from d0 m out to rmax m, with the running horizon (the highest occluder angle so
/// far) and an early end once nothing in reach can rise above it (zmax: the highest target anywhere). rings: (lo, hi,
/// x0, y0, cell): n x n rasters of the min / max heights above sea level of the cells [x0 + i cell, x0 + (i + 1) cell)
/// x [y0 + j cell, ...) (row j north), nested (each the next's middle). r_occ / r_tgt: the earth's radius the
/// occluders' / targets' drop goes by (d^2 / 2r). packed: mark each visible block directly in a big-endian
/// bit vector as in numpy.packbits, returning (k, 1, ceil(blocks * blocks / 8)) arrays for the viewpoint cache.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
#[pyo3(signature = (rings, views, azimuths, gran, d0, rmax, r_occ, r_tgt, *, packed=false))]
pub fn far_pvs<'py>(
    py: Python<'py>,
    rings: Vec<(
        PyReadonlyArray2<'py, f32>,
        PyReadonlyArray2<'py, f32>,
        f64,
        f64,
        f64,
    )>,
    views: PyReadonlyArray2<'py, f64>,
    azimuths: usize,
    gran: usize,
    d0: f64,
    rmax: f64,
    r_occ: f64,
    r_tgt: f64,
    packed: bool,
) -> PyResult<Vec<Bound<'py, PyArray3<u8>>>> {
    let rules = Rules {
        azimuths,
        gran,
        d0,
        rmax,
        r_occ,
        r_tgt,
    };
    validate(rings.len(), rules)?;
    with_rings(&rings, |rs| {
        let v = views.as_array();
        if v.ncols() != 3 {
            return Err(PyValueError::new_err("far_pvs: views (k, 3): x, y, eye"));
        }
        let xyz: Vec<[f64; 3]> = v.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect();
        let trace = if packed {
            rays::trace::<true>
        } else {
            rays::trace::<false>
        };
        images(py, xyz.len(), py.detach(|| trace(rs, &xyz, rules)))
    })
}

#[pyfunction]
fn far_pvs_misses<'py>(
    py: Python<'py>,
    rings: Vec<Pair<'py>>,
    keys: Vec<(f64, f64)>,
    step: f64,
    eyes: Vec<f64>,
    class: isize,
    options: (usize, usize, f64, f64, f64, f64),
) -> PyResult<(Vec<usize>, Images<'py>)> {
    let (azimuths, gran, d0, rmax, r_occ, r_tgt) = options;
    let rules = Rules {
        azimuths,
        gran,
        d0,
        rmax,
        r_occ,
        r_tgt,
    };
    with_rings(&rings, |rs| {
        let (at, views) = py
            .detach(|| rays::viewpoints(rs, &keys, step, &eyes, class))
            .map_err(|err| match err {
                ViewError::EyeClass => PyIndexError::new_err("tuple index out of range"),
                ViewError::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
                ViewError::Infinite => {
                    PyOverflowError::new_err("cannot convert float infinity to integer")
                }
            })?;
        if at.is_empty() {
            return Ok((at, Vec::new()));
        }
        validate(rs.len(), rules)?;
        let out = py.detach(|| rays::trace::<true>(rs, &views, rules));
        Ok((at, images(py, views.len(), out)?))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_RAYS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_pvs_misses, m)?)
}
