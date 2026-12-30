#[path = "../../world-server/src/guide_ink.rs"]
mod core;
use core::{Font, Fraction, Glyph, Pair, Point, Quad, Shield, Style, Triangle};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
};
use std::collections::HashMap;

#[pyclass(frozen, module = "earthfast")]
struct SignFont(Font);
fn missing(c: char) -> PyErr {
    PyKeyError::new_err(c.to_string())
}

#[pymethods]
impl SignFont {
    #[new]
    fn new(cap: f64, rows: Vec<(char, f64, [f64; 4], [f64; 4])>) -> PyResult<Self> {
        if !(cap > 0.0 && cap.is_finite()) {
            return Err(PyValueError::new_err("invalid glyph height"));
        }
        let glyphs = rows
            .into_iter()
            .map(|(c, advance, bounds, uv)| {
                (
                    c,
                    Glyph {
                        advance,
                        bounds,
                        uv,
                    },
                )
            })
            .collect();
        Ok(Self(Font { cap, glyphs }))
    }
    fn normalize(&self, value: &str, decomposed: HashMap<char, String>) -> String {
        self.0.normalize(value, &decomposed)
    }
    fn width(&self, value: &str, height: f64, guide: bool) -> PyResult<f64> {
        self.0.width(value, height, guide).map_err(missing)
    }
    fn letters(
        &self,
        value: &str,
        y: f64,
        baseline: f64,
        height: f64,
        limit: f64,
        style: &str,
    ) -> PyResult<Vec<Quad>> {
        let style = match style {
            "guide" => Style::Guide,
            "black" => Style::Black,
            "mile" => Style::Mile,
            "standard" => Style::Standard,
            _ => return Err(PyValueError::new_err("unknown lettering style")),
        };
        self.0
            .letters(value, y, baseline, height, limit, style)
            .map_err(missing)
    }
    fn fraction(
        &self,
        denominator: &str,
        y: f64,
        baseline: f64,
        height: f64,
    ) -> PyResult<Fraction> {
        self.0
            .fraction(denominator, y, baseline, height)
            .map_err(missing)
    }
}

#[pyfunction]
fn sign_shield(kind: &str, state: &str, y: f64, bottom: f64, w: f64, h: f64, mile: bool) -> Shield {
    core::shield(kind, state, y, bottom, w, h, mile)
}
#[pyfunction]
fn sign_divider(inner: Vec<Pair>, bottom: f64) -> Vec<Triangle> {
    core::divider(&inner, bottom)
}
#[pyfunction]
fn sign_up_arrow(y: f64, bottom: f64) -> ([Point; 4], [Point; 3]) {
    core::up_arrow(y, bottom)
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("GUIDE_INK_ABI", 1)?;
    m.add_class::<SignFont>()?;
    m.add_function(wrap_pyfunction!(sign_shield, m)?)?;
    m.add_function(wrap_pyfunction!(sign_divider, m)?)?;
    m.add_function(wrap_pyfunction!(sign_up_arrow, m)?)?;
    Ok(())
}
