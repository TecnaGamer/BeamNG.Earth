//! Convert typed grid views, options and scalar errors at the extension boundary.
use super::sizing::{self, Grid, GroundRing, RegionError, SetArgs, TexRules};
use numpy::{ndarray::ArrayView2, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
};

impl<T: Copy> Grid<T> for ArrayView2<'_, T> {
    fn rows(&self) -> usize {
        self.nrows()
    }
    fn cols(&self) -> usize {
        self.ncols()
    }
    fn contiguous(&self) -> Option<&[T]> {
        self.as_slice()
    }
    fn at(&self, j: usize, i: usize) -> T {
        self[[j, i]]
    }
}

type Heights<'py> = (PyReadonlyArray2<'py, f32>, f64, f64, f64);

#[pyfunction]
fn far_pvs_region_top(
    py: Python<'_>,
    rings: Vec<Heights<'_>>,
    cx: f64,
    cy: f64,
    half: f64,
) -> PyResult<Option<f64>> {
    let views: Vec<_> = rings
        .iter()
        .map(|(a, x, y, c)| (a.as_array(), *x, *y, *c))
        .collect();
    py.detach(|| sizing::region_top(views.into_iter(), cx, cy, half))
        .map_err(|e| match e {
            RegionError::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
            RegionError::Infinite => {
                PyOverflowError::new_err("cannot convert float infinity to integer")
            }
            RegionError::Empty => PyValueError::new_err(
                "zero-size array to reduction operation maximum which has no identity",
            ),
        })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("FAR_SIZING_ABI", 1)?;
    m.add_function(wrap_pyfunction!(far_pvs_region_top, m)?)
}

/// farpvs.Set.tex_px of many tiles at once: tiles (k, 8) [x0, y0, x1, y1, level, size, full, top] (top: the most
/// the tile may get, 0: full). Returns (px, hidden) per tile. sats: the set's per-ring summed-area tables (sat, x0, y0,
/// block m, blocks); rings: (lo, slopes, x0, y0, cell) per ring, finest first; set: (cx, cy, half, reach, eye_top or
/// None, ppr, empty); rules: (MIN_LEVEL, NEAR_M, SLOPE_MIN_LEVEL, SLOPE_NEAR_M, OVERSAMPLE, ANISO, R_OCC, SLOPE_PX_MIN,
/// TEX_PX, SLOPE_SIZING, SLOPE_QUANTILE). The GIL is released while they are worked out.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
pub fn far_pvs_tex_px<'py>(
    py: Python<'py>,
    sats: Vec<(PyReadonlyArray2<'py, i32>, f64, f64, f64, i64)>,
    rings: Vec<(
        PyReadonlyArray2<'py, f32>,
        PyReadonlyArray2<'py, f32>,
        f64,
        f64,
        f64,
    )>,
    set: (f64, f64, f64, f64, Option<f64>, f64, bool),
    rules: (i64, f64, i64, f64, f64, f64, f64, i64, i64, bool, f64),
    tiles: PyReadonlyArray2<'py, f64>,
) -> PyResult<(Vec<i64>, Vec<bool>)> {
    let t = tiles.as_array();
    if t.ncols() != 8 {
        return Err(PyValueError::new_err("far_pvs_tex_px: tiles (k, 8)"));
    }
    for (lo, sl, ..) in &rings {
        if lo.as_array().shape() != sl.as_array().shape() {
            return Err(PyValueError::new_err(
                "far_pvs_tex_px: lo and slope rasters of the same size",
            ));
        }
    }
    for (sat, _, _, _, n) in &sats {
        let a = sat.as_array();
        let s = a.shape();
        if *n < 0 || s[0] < *n as usize + 1 || s[1] < *n as usize + 1 {
            return Err(PyValueError::new_err(
                "far_pvs_tex_px: summed-area tables (n + 1, n + 1)",
            ));
        }
    }
    let sv: Vec<_> = sats
        .iter()
        .map(|(a, x0, y0, b, n)| (a.as_array(), *x0, *y0, *b, *n))
        .collect();
    let rv: Vec<GroundRing<_>> = rings
        .iter()
        .map(|(lo, sl, x0, y0, cell)| GroundRing {
            lo: lo.as_array(),
            sl: sl.as_array(),
            x0: *x0,
            y0: *y0,
            cell: *cell,
        })
        .collect();
    let st = SetArgs {
        cx: set.0,
        cy: set.1,
        half: set.2,
        reach: set.3,
        eye_top: set.4,
        ppr: set.5,
        empty: set.6,
    };
    let rules = TexRules {
        min_level: rules.0,
        near_m: rules.1,
        slope_min_level: rules.2,
        slope_near_m: rules.3,
        oversample: rules.4,
        aniso: rules.5,
        r_occ: rules.6,
        slope_px_min: rules.7,
        tex_px: rules.8,
        slope_sizing: rules.9,
        quantile: rules.10,
    };

    // Borrow the same immutable buffers through detach. Read one row at
    // a time, including non-contiguous tile arrays, without a second batch.
    let work = || {
        sizing::sizes(
            &sv,
            &rv,
            &st,
            &rules,
            (0..t.nrows()).map(|i| std::array::from_fn(|j| t[[i, j]])),
        )
    };
    Ok(if t.nrows() > 64 {
        py.detach(work)
    } else {
        work()
    })
}
