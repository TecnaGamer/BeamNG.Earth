//! Filters and the terrain horizon used by the regional sun fit and per-tile relighting.
use numpy::ndarray::{Array2, ArrayView2};
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
use pyo3::{exceptions::PyValueError, prelude::*};

fn box_mean(src: ArrayView2<f32>, radius: usize) -> Array2<f32> {
    let (h, w) = src.dim();
    // The original first summed down each column, then across the integral image in float64.
    let mut prefix = Array2::<f64>::zeros((h + 1, w + 1));
    let mut cols = vec![0.; w];
    for y in 0..h {
        let mut row = 0.;
        for x in 0..w {
            cols[x] += src[[y, x]] as f64;
            row += cols[x];
            prefix[[y + 1, x + 1]] = row;
        }
    }
    Array2::from_shape_fn((h, w), |(y, x)| {
        let y0 = y.saturating_sub(radius);
        let x0 = x.saturating_sub(radius);
        let y1 = (y + 1).saturating_add(radius).min(h);
        let x1 = (x + 1).saturating_add(radius).min(w);
        let sum = prefix[[y1, x1]] - prefix[[y0, x1]] - prefix[[y1, x0]] + prefix[[y0, x0]];
        (sum * (1.0 / ((y1 - y0) * (x1 - x0)) as f64)) as f32
    })
}

#[pyfunction]
pub fn shadow_box<'py>(
    py: Python<'py>,
    src: PyReadonlyArray2<'py, f32>,
    radius: usize,
) -> Bound<'py, PyArray2<f32>> {
    let src = src.as_array();
    py.detach(|| box_mean(src, radius)).into_pyarray(py)
}

#[pyfunction]
pub fn shadow_normals<'py>(
    py: Python<'py>,
    heights: PyReadonlyArray2<'py, f64>,
    res: f64,
) -> PyResult<(
    Bound<'py, PyArray2<f32>>,
    Bound<'py, PyArray2<f32>>,
    Bound<'py, PyArray2<f32>>,
)> {
    let a = heights.as_array();
    let (h, w) = a.dim();
    if h < 2 || w < 2 {
        return Err(PyValueError::new_err(
            "normals: both axes need at least two heights",
        ));
    }
    let (x, y, z) = py.detach(|| {
        let mut x = Array2::zeros((h, w));
        let mut y = x.clone();
        let mut z = x.clone();
        for r in 0..h {
            let (top, bot) = (r.saturating_sub(1), (r + 1).min(h - 1));
            for c in 0..w {
                let (left, right) = (c.saturating_sub(1), (c + 1).min(w - 1));
                let dx = -(a[[r, right]] - a[[r, left]]) / ((right - left) as f64 * res);
                let dy = (a[[bot, c]] - a[[top, c]]) / ((bot - top) as f64 * res);
                let norm = (dx * dx + dy * dy + 1.0).sqrt();
                x[[r, c]] = (dx / norm) as f32;
                y[[r, c]] = (dy / norm) as f32;
                z[[r, c]] = (1.0 / norm) as f32;
            }
        }
        (x, y, z)
    });
    Ok((x.into_pyarray(py), y.into_pyarray(py), z.into_pyarray(py)))
}

#[path = "../../world-server/src/sun_fit.rs"]
pub(crate) mod core;

#[pyclass]
pub struct ShadowMarch(Option<core::Horizon>);

#[pymethods]
impl ShadowMarch {
    #[new]
    fn new(
        heights: PyReadonlyArray2<'_, f32>,
        res: f64,
        pad: usize,
        n: usize,
        az: f64,
        stop: f64,
        growth: f64,
        batch: usize,
    ) -> PyResult<Self> {
        let march = core::Horizon::new(
            heights.as_array().dim(),
            res,
            pad,
            n,
            az,
            stop,
            growth,
            batch,
        )
        .map_err(PyValueError::new_err)?;
        heights.as_slice()?;
        Ok(Self(Some(march)))
    }
    fn pending(&self) -> bool {
        self.0.as_ref().is_some_and(core::Horizon::pending)
    }
    fn advance(&mut self, py: Python<'_>, heights: PyReadonlyArray2<'_, f32>) -> PyResult<()> {
        let march = self
            .0
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("march already finished"))?;
        let shape = heights.as_array().dim();
        let hp = heights.as_slice()?;
        py.detach(|| march.advance(hp, shape))
            .map_err(PyValueError::new_err)
    }
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyArray2<f32>>> {
        if self.pending() {
            return Err(PyValueError::new_err("march still pending"));
        }
        let (n, best) = self
            .0
            .take()
            .ok_or_else(|| PyValueError::new_err("march already finished"))?
            .finish();
        Ok(Array2::from_shape_vec((n, n), best)
            .unwrap()
            .into_pyarray(py))
    }
}

/// Scratch only. No Python array borrows span a pacing point.
#[pyclass]
pub struct SunRow(core::Exposure);

#[pymethods]
impl SunRow {
    #[new]
    fn new(
        horizontal: PyReadonlyArray2<'_, f32>,
        up: PyReadonlyArray2<'_, f32>,
        horizon: PyReadonlyArray2<'_, f32>,
        centered: numpy::PyReadonlyArray1<'_, f32>,
        dark: numpy::PyReadonlyArray1<'_, bool>,
    ) -> PyResult<Self> {
        let a = horizontal.as_array();
        let n = a.len();
        if n == 0
            || a.dim() != up.as_array().dim()
            || a.dim() != horizon.as_array().dim()
            || n != centered.as_array().len()
            || n != dark.as_array().len()
        {
            return Err(PyValueError::new_err(
                "sun_scores: inconsistent sample counts",
            ));
        }
        Ok(Self(core::Exposure::new(n)))
    }

    fn score(
        &mut self,
        py: Python<'_>,
        horizontal: PyReadonlyArray2<'_, f32>,
        up: PyReadonlyArray2<'_, f32>,
        horizon: PyReadonlyArray2<'_, f32>,
        centered: numpy::PyReadonlyArray1<'_, f32>,
        dark: numpy::PyReadonlyArray1<'_, bool>,
        variance: f64,
        elevation: f64,
    ) -> PyResult<(f64, f64)> {
        let (a, z, ht) = (horizontal.as_array(), up.as_array(), horizon.as_array());
        let (lc, dark) = (centered.as_array(), dark.as_array());
        let n = a.len();
        if n == 0
            || n != self.0.direct.len()
            || a.dim() != z.dim()
            || a.dim() != ht.dim()
            || n != lc.len()
            || n != dark.len()
        {
            return Err(PyValueError::new_err(
                "sun_scores: inconsistent sample counts",
            ));
        }
        Ok(py.detach(|| {
            let score = if let (Some(x), Some(y), Some(h), Some(d)) =
                (a.as_slice(), z.as_slice(), ht.as_slice(), dark.as_slice())
            {
                self.0
                    .illuminate(elevation, (0..n).map(|i| (x[i], y[i], h[i], d[i])))
            } else {
                let samples = a
                    .iter()
                    .zip(z.iter())
                    .zip(ht.iter())
                    .zip(dark.iter())
                    .map(|(((&x, &y), &h), &d)| (x, y, h, d));
                self.0.illuminate(elevation, samples)
            };
            // Preserve the server's deterministic single precision reduction order.
            let direct = &mut self.0.direct;
            let mean = crate::dmmatmul::sum1_f32(n, |i| direct[i]) / n as f32;
            for v in direct.iter_mut() {
                *v -= mean;
            }
            let cov = crate::dmmatmul::dot1_f32(n, |i| direct[i] * lc[i]) as f64;
            let var = crate::dmmatmul::dot1_f32(n, |i| direct[i] * direct[i]) as f64 + 1e-12;
            let r = cov / (var * variance).sqrt();
            (r * r.abs(), score)
        }))
    }
}

#[pyfunction]
fn sun_limit(high: f64, low: f64, elevation: f64) -> PyResult<f64> {
    core::march_limit(high, low, elevation)
        .ok_or_else(|| pyo3::exceptions::PyZeroDivisionError::new_err("float division by zero"))
}
#[pyfunction]
fn sun_angles(previous: Option<(f64, f64)>) -> (Vec<f64>, Vec<f64>) {
    core::angles(previous)
}
#[pyfunction]
fn sun_winner(
    r2: PyReadonlyArray2<'_, f64>,
    mcc: PyReadonlyArray2<'_, f64>,
) -> PyResult<(usize, usize)> {
    let (a, b) = (r2.as_array(), mcc.as_array());
    if a.dim() != b.dim() {
        return Err(PyValueError::new_err("inconsistent score grids"));
    }
    let i = core::winner(a.iter().copied().zip(b.iter().copied()))
        .ok_or_else(|| PyValueError::new_err("attempt to get argmax of an empty sequence"))?;
    Ok((i / a.ncols(), i % a.ncols()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHADOW_BATCH_ABI", 1)?;
    m.add("SUN_SEARCH", (core::FACTORS, core::MIN_EL, core::MAX_EL))?;
    m.add_class::<ShadowMarch>()?;
    m.add_class::<SunRow>()?;
    m.add_function(wrap_pyfunction!(sun_limit, m)?)?;
    m.add_function(wrap_pyfunction!(sun_angles, m)?)?;
    m.add_function(wrap_pyfunction!(sun_winner, m)?)?;
    Ok(())
}
