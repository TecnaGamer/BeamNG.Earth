//! Prepare a far photo's height grid and footprint for the existing rock kernels.
//! Keep the caller's numeric objects intact for the snow and final photo passes.
use numpy::{PyArrayDyn, PyUntypedArrayMethods};
use pyo3::{prelude::*, types::PyTuple};

type Obj<'py> = Bound<'py, PyAny>;
type Packed<'py> = (Obj<'py>, Bound<'py, PyTuple>);

/// Name the argument whose conversion failed, as PyO3 does for a function's own parameters.
pub(crate) fn argument<T, E: Into<PyErr>>(
    py: Python<'_>,
    name: &str,
    value: Result<T, E>,
) -> PyResult<T> {
    value.map_err(|e| {
        let e = e.into();
        let note = format!("while processing '{name}'");
        let _ = e.value(py).call_method1(pyo3::intern!(py, "add_note"), (note,)); // Python 3.11
        e
    })
}

// Reuse only plain ndarrays of the canonical dtype. Subclasses, other byte
// orders and array protocols still go through NumPy's normal conversion.
fn canonical<T: numpy::Element>(value: &Obj<'_>) -> bool {
    value
        .cast_exact::<PyArrayDyn<T>>()
        .is_ok_and(|a| a.dtype().is(&numpy::dtype::<T>(value.py())))
}

fn heights<'py>(grid: &Obj<'py>) -> PyResult<Obj<'py>> {
    if canonical::<f64>(grid) {
        return Ok(grid.clone());
    }
    let py = grid.py();
    let np = py.import(pyo3::intern!(py, "numpy"))?;
    np.call_method1(
        pyo3::intern!(py, "asarray"),
        (grid, np.getattr(pyo3::intern!(py, "float64"))?),
    )
}

fn pack<'py>(
    frame: &Obj<'py>,
    grid: Obj<'py>,
    [x0, y0, size, ux0, uy0, usp]: [&Obj<'py>; 6],
) -> PyResult<Packed<'py>> {
    let lat = frame.getattr(pyo3::intern!(frame.py(), "lat0"))?;
    let lon = frame.getattr(pyo3::intern!(frame.py(), "lon0"))?;
    let area = PyTuple::new(frame.py(), [x0, y0, size, ux0, uy0, usp, &lat, &lon])?;
    Ok((grid, area))
}

#[pyfunction]
#[allow(non_snake_case, clippy::too_many_arguments)]
fn inputs<'py>(
    frame: &Obj<'py>,
    x0: &Obj<'py>,
    y0: &Obj<'py>,
    size: &Obj<'py>,
    U: &Obj<'py>,
    ux0: &Obj<'py>,
    uy0: &Obj<'py>,
    usp: &Obj<'py>,
) -> PyResult<Packed<'py>> {
    pack(frame, heights(U)?, [x0, y0, size, ux0, uy0, usp])
}

#[pyfunction]
fn tile_inputs<'py>(
    frame: &Obj<'py>,
    x0: &Obj<'py>,
    y0: &Obj<'py>,
    size: &Obj<'py>,
    px: &Obj<'py>,
    grid: &Obj<'py>,
) -> PyResult<Option<Packed<'py>>> {
    if grid.is_none() {
        return Ok(None);
    }
    let py = frame.py();
    let imagery = py.import(pyo3::intern!(py, "imagery"))?;
    let g = heights(grid)?;
    let [rows, cols] = g.cast::<PyArrayDyn<f64>>()?.shape() else {
        return Ok(None);
    };
    if *rows < 2 || *cols < 2 {
        return Ok(None);
    }
    // Share the imagery renderer's exact gutter policy. Heights cover the
    // original footprint, so their spacing uses its width without the gutter.
    let intervals = *cols - 1;
    let square = imagery.call_method1(pyo3::intern!(py, "gutter_square"), (x0, y0, size, px))?;
    let (x, y, side): (Obj<'py>, Obj<'py>, Obj<'py>) = square.extract()?;
    let spacing = size.div(intervals)?;
    pack(frame, g, [&x, &y, &side, x0, y0, &spacing]).map(Some)
}

#[pyfunction]
#[allow(non_snake_case, clippy::too_many_arguments)]
fn rock<'py>(
    rgb: &Obj<'py>,
    frame: &Obj<'py>,
    x0: &Obj<'py>,
    y0: &Obj<'py>,
    size: &Obj<'py>,
    U: &Obj<'py>,
    ux0: &Obj<'py>,
    uy0: &Obj<'py>,
    usp: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = rgb.py();
    let (original, pixels) = if canonical::<u8>(rgb) {
        (rgb.clone(), rgb.clone())
    } else {
        let np = py.import(pyo3::intern!(py, "numpy"))?;
        let array = np.getattr(pyo3::intern!(py, "asarray"))?;
        let original = array.call1((rgb,))?;
        let pixels = array.call1((&original, np.getattr(pyo3::intern!(py, "uint8"))?))?;
        (original, pixels)
    };
    let (g, area) = pack(frame, heights(U)?, [x0, y0, size, ux0, uy0, usp])?;
    let image = argument(py, "rgb", pixels.extract())?;
    let u = argument(py, "u", g.extract())?;
    let area = argument(py, "area", area.extract())?;
    // The shared renderer validates shapes and detaches during the pixel loop.
    // Flat terrain returns the first array, even if the kernel needed a copy.
    Ok(
        match crate::rock(py, image, u, area)? {
            Some(image) => image.into_any(),
            None => original,
        },
    )
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "rockface")?;
    api.add_function(wrap_pyfunction!(inputs, &api)?)?;
    api.add_function(wrap_pyfunction!(tile_inputs, &api)?)?;
    api.add_function(wrap_pyfunction!(rock, &api)?)?;
    m.add_submodule(&api)?;
    m.add("ROCK_INPUTS_ABI", 1)
}
