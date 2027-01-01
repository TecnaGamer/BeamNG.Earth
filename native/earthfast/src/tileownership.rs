//! One immutable geographic test per cached tile, shared by scalar and bulk callers.
#[path = "../../world-server/src/tile_ownership.rs"]
mod core;
use numpy::ndarray::{Array, Zip};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArrayDyn, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyclass(frozen, module = "earthfast")]
struct GeoOwnership(core::TileOwnership);

#[pymethods]
impl GeoOwnership {
    #[new]
    fn new(origin: (f64, f64), zoom: u32, key: (i64, i64), edge: f64) -> PyResult<Self> {
        core::TileOwnership::new(origin, zoom, key, edge)
            .map(Self)
            .ok_or_else(|| PyValueError::new_err("invalid tile zoom"))
    }
    fn corners(&self) -> [[f64; 2]; 4] {
        self.0.corners()
    }
    fn bounds(&self) -> [f64; 4] {
        self.0.bounds()
    }
    fn inner(&self) -> [f64; 4] {
        self.0.inner()
    }
    fn owns(&self, x: f64, y: f64) -> bool {
        self.0.owns(x, y)
    }

    fn mask<'py>(
        &self,
        py: Python<'py>,
        x: PyReadonlyArrayDyn<'py, f64>,
        y: PyReadonlyArrayDyn<'py, f64>,
    ) -> PyResult<Bound<'py, PyArray1<bool>>> {
        if x.shape() != y.shape() || !x.is_aligned() || !y.is_aligned() {
            return Err(PyValueError::new_err(
                "expected equal, aligned coordinate grids",
            ));
        }
        let (a, b) = (x.as_array(), y.as_array());
        let run = || -> Vec<bool> {
            if let (Some(xs), Some(ys)) = (a.as_slice(), b.as_slice()) {
                xs.iter()
                    .zip(ys)
                    .map(|(&u, &v)| self.0.owns(u, v))
                    .collect()
            } else {
                // Visit the output in logical row order without expanding
                // either input, including zero-stride broadcast axes.
                let mut output = Array::from_elem(a.raw_dim(), false);
                Zip::from(&mut output)
                    .and(&a)
                    .and(&b)
                    .for_each(|out, &u, &v| *out = self.0.owns(u, v));
                output.into_raw_vec_and_offset().0
            }
        };
        let result = if a.len() >= 1024 {
            py.detach(run)
        } else {
            run()
        };
        Ok(result.into_pyarray(py))
    }
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("GEO_OWNERSHIP_ABI", 1)?;
    m.add_class::<GeoOwnership>()
}
