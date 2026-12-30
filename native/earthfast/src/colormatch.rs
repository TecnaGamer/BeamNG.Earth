//! Regional flight-seam analysis. The worker's duty cycle is observed between filter passes.
use numpy::ndarray::{Array2, Array3, ArrayView2, ArrayViewMut3};
use numpy::{IntoPyArray, PyArray1, PyArray2, PyArray3, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::{exceptions::PyValueError, prelude::*};

pub(crate) fn rf_pass(mut x: ArrayViewMut3<f32>, cut: ArrayView2<bool>, a: f32) {
    let (rows, cols, channels) = x.dim();
    for r in 0..rows {
        for c in 1..cols {
            let f = if cut[[r, c]] { 0. } else { a };
            for k in 0..channels {
                let cur = x[[r, c, k]];
                x[[r, c, k]] = cur + f * (x[[r, c - 1, k]] - cur);
            }
        }
        for c in (0..cols.saturating_sub(1)).rev() {
            let f = if cut[[r, c + 1]] { 0. } else { a };
            for k in 0..channels {
                let cur = x[[r, c, k]];
                x[[r, c, k]] = cur + f * (x[[r, c + 1, k]] - cur);
            }
        }
    }
}

fn dilate(mask: ArrayView2<bool>) -> Array2<bool> {
    let (h, w) = mask.dim();
    Array2::from_shape_fn((h, w), |(r, c)| {
        (r.saturating_sub(1)..=(r + 1).min(h - 1))
            .any(|y| (c.saturating_sub(1)..=(c + 1).min(w - 1)).any(|x| mask[[y, x]]))
    })
}

#[pyfunction]
pub fn colour_dilate<'py>(
    py: Python<'py>,
    mask: PyReadonlyArray2<'py, bool>,
    radius: i32,
) -> Bound<'py, PyArray2<bool>> {
    let a = mask.as_array();
    py.detach(|| (0..radius).fold(a.to_owned(), |m, _| dilate(m.view())))
        .into_pyarray(py)
}

#[path = "../../world-server/src/colour.rs"]
mod core;

use pyo3::exceptions::PyZeroDivisionError;

fn mask(h: usize, w: usize, cut: Option<ArrayView2<bool>>) -> PyResult<core::Mask> {
    if cut.is_some_and(|m| m.dim() != (h, w)) {
        return Err(PyValueError::new_err("cut shape differs from image"));
    }
    Ok(cut.map(|m| m.iter().copied().collect()))
}

fn invalid() -> PyErr {
    PyValueError::new_err("invalid colour filter state")
}

#[pyclass]
struct ColourBlur(Option<core::Blur>);

#[pymethods]
impl ColourBlur {
    #[new]
    fn new(
        py: Python<'_>,
        image: PyReadonlyArray3<'_, f32>,
        sigma: f64,
        iters: i32,
        cut: Option<PyReadonlyArray2<'_, bool>>,
    ) -> PyResult<Self> {
        let a = image.as_array();
        let (h, w, _) = a.dim();
        let cut = cut.as_ref().map(|m| m.as_array());
        py.detach(|| {
            let cut = mask(h, w, cut)?;
            let b = core::Blur::new(a.dim(), a.iter().copied().collect(), cut, sigma, iters)
                .map_err(PyZeroDivisionError::new_err)?;
            Ok(Self(Some(b)))
        })
    }
    fn pending(&self) -> bool {
        self.0.as_ref().is_some_and(core::Blur::pending)
    }
    fn advance(&mut self, py: Python<'_>) -> PyResult<()> {
        let b = self
            .0
            .as_mut()
            .filter(|b| b.pending())
            .ok_or_else(invalid)?;
        py.detach(|| b.advance());
        Ok(())
    }
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyArray3<f32>>> {
        if self.pending() {
            return Err(invalid());
        }
        let b = self.0.take().ok_or_else(invalid)?;
        Ok(Array3::from_shape_vec(b.shape, b.finish())
            .unwrap()
            .into_pyarray(py))
    }
}

#[pyclass]
struct ColourRatio(Option<core::Ratio>);

#[pymethods]
impl ColourRatio {
    #[new]
    fn new(
        py: Python<'_>,
        u: PyReadonlyArray3<'_, f32>,
        s2: PyReadonlyArray3<'_, f32>,
        weights: PyReadonlyArray2<'_, f32>,
        sigma: f64,
        robust: usize,
        tau: f32,
        eps: f32,
        usgs: bool,
        cut: Option<PyReadonlyArray2<'_, bool>>,
    ) -> PyResult<Self> {
        let shape = u.as_array().dim();
        let (h, w, c) = shape;
        let w0 = weights.as_array();
        if c != 3 || s2.as_array().dim() != shape || w0.dim() != (h, w) {
            return Err(PyValueError::new_err("invalid colour-ratio inputs"));
        }
        let cut = cut.as_ref().map(|m| m.as_array());
        py.detach(|| {
            let a = core::Ratio::new(
                shape,
                mask(h, w, cut)?,
                w0.iter().copied().collect(),
                sigma,
                robust,
                tau,
                eps,
                usgs,
            );
            Ok(Self(Some(a)))
        })
    }
    fn pending(&self) -> bool {
        self.0.as_ref().is_some_and(|r| !r.done())
    }
    fn filtering(&self) -> bool {
        self.0.as_ref().is_some_and(core::Ratio::filtering)
    }
    fn begin(
        &mut self,
        py: Python<'_>,
        u: PyReadonlyArray3<'_, f32>,
        s2: PyReadonlyArray3<'_, f32>,
    ) -> PyResult<()> {
        let a = self
            .0
            .as_mut()
            .filter(|a| !a.done() && !a.filtering())
            .ok_or_else(invalid)?;
        let (u, s) = (u.as_array(), s2.as_array());
        if a.shape != u.dim() || a.shape != s.dim() {
            return Err(invalid());
        }
        py.detach(|| {
            a.begin(
                u.as_standard_layout().as_slice().unwrap(),
                s.as_standard_layout().as_slice().unwrap(),
            )
        })
        .map_err(PyZeroDivisionError::new_err)
    }
    fn advance(&mut self, py: Python<'_>, weights: PyReadonlyArray2<'_, f32>) -> PyResult<()> {
        let a = self
            .0
            .as_mut()
            .filter(|a| a.filtering())
            .ok_or_else(invalid)?;
        let w0 = weights.as_array();
        if w0.dim() != (a.shape.0, a.shape.1) {
            return Err(invalid());
        }
        py.detach(|| a.advance(w0.iter().copied()));
        Ok(())
    }
    fn finish<'py>(
        &mut self,
        py: Python<'py>,
    ) -> PyResult<(
        Bound<'py, PyArray3<f32>>,
        Bound<'py, PyArray2<f32>>,
        Option<Bound<'py, PyArray3<f32>>>,
    )> {
        if self.pending() {
            return Err(invalid());
        }
        let a = self.0.take().ok_or_else(invalid)?;
        let shape = a.shape;
        let (sm, w, lu) = a.finish();
        let rgb = |data| {
            Array3::from_shape_vec(shape, data)
                .unwrap()
                .into_pyarray(py)
        };
        Ok((
            rgb(sm),
            Array2::from_shape_vec((shape.0, shape.1), w)
                .unwrap()
                .into_pyarray(py),
            lu.map(rgb),
        ))
    }
}

type Indices<'py> = Bound<'py, PyArray1<i64>>;

#[pyclass]
struct SeamComponents(Option<core::Components>);

#[pymethods]
impl SeamComponents {
    #[new]
    fn new(py: Python<'_>, mask: PyReadonlyArray2<'_, bool>) -> Self {
        let m = mask.as_array();
        Self(Some(py.detach(|| {
            core::Components::new(m.ncols(), m.iter().copied())
        })))
    }
    fn pending(&self) -> bool {
        self.0.as_ref().is_some_and(core::Components::pending)
    }
    fn advance(&mut self, py: Python<'_>) -> PyResult<()> {
        let a = self
            .0
            .as_mut()
            .filter(|a| a.pending())
            .ok_or_else(invalid)?;
        py.detach(|| a.advance());
        Ok(())
    }
    fn finish<'py>(
        &mut self,
        py: Python<'py>,
    ) -> PyResult<(Indices<'py>, Indices<'py>, Indices<'py>)> {
        if self.pending() {
            return Err(invalid());
        }
        let a = self.0.take().ok_or_else(invalid)?;
        let (ys, xs, roots) = py.detach(|| a.finish());
        Ok((
            ys.into_pyarray(py),
            xs.into_pyarray(py),
            roots.into_pyarray(py),
        ))
    }
    fn groups<'py>(
        &mut self,
        py: Python<'py>,
    ) -> PyResult<(Indices<'py>, Indices<'py>, Vec<(usize, usize, i64)>)> {
        if self.pending() {
            return Err(invalid());
        }
        let a = self.0.take().ok_or_else(invalid)?;
        let (ys, xs, ranges) = py.detach(|| a.groups());
        Ok((ys.into_pyarray(py), xs.into_pyarray(py), ranges))
    }
}

#[pyfunction]
fn seam_components<'py>(
    py: Python<'py>,
    mask: PyReadonlyArray2<'_, bool>,
) -> PyResult<(Indices<'py>, Indices<'py>, Indices<'py>)> {
    let mut a = SeamComponents::new(py, mask);
    while a.pending() {
        a.advance(py)?;
    }
    a.finish(py)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("COLOUR_BATCH_ABI", 1)?;
    m.add_class::<ColourBlur>()?;
    m.add_class::<ColourRatio>()?;
    m.add_class::<SeamComponents>()?;
    m.add_function(wrap_pyfunction!(seam_components, m)?)
}
