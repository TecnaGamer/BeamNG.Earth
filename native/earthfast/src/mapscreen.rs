//! Value-only adapter. No interaction with connections or terrain here.
mod core;
use core::{Bounds, Error, Screen, View};
use pyo3::{
    exceptions::{PyOverflowError, PyZeroDivisionError},
    prelude::*,
};

#[pyfunction]
fn map_screen_widths(
    eye: (f64, f64, f64),
    forward: (f64, f64, f64),
    ground: f64,
    fov_degrees: f64,
    screen: (f64, f64, f64, i64, i64),
    tiles: Vec<(Bounds, i64)>,
) -> PyResult<Vec<i64>> {
    let (aspect, height, oversample, minimum, offscreen) = screen;
    let screen = Screen {
        aspect,
        height,
        oversample,
        minimum,
        offscreen,
    };
    View {
        eye,
        forward,
        ground,
        fov_degrees,
    }
    .widths(&screen, &tiles, crate::py_hypot)
    .map_err(|e| match e {
        Error::ZeroDivision => PyZeroDivisionError::new_err("float division by zero"),
        Error::InfiniteExponent => {
            PyOverflowError::new_err("cannot convert float infinity to integer")
        }
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MAP_SCREEN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(map_screen_widths, m)?)
}
