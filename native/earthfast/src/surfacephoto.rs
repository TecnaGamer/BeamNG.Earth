//! The terrain post-processing kernels work on _read_ter's private copy.
//! Server staging still owns publication order and the PNG codec.
mod core;
use self::core::{Photo, Winter};
use numpy::{
    IntoPyArray, PyReadonlyArray1, PyReadonlyArray3, PyReadwriteArray2, PyUntypedArrayMethods,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

type Changes<'py> = Option<(usize, Bound<'py, PyBytes>, Vec<u8>)>;

fn publish<'py>(
    py: Python<'py>,
    layer: &[u8],
    local: &[u8],
    count: usize,
    masks: Vec<u8>,
) -> PyResult<Changes<'py>> {
    if count == 0 {
        return Ok(None);
    }
    let bytes = PyBytes::new_with(py, layer.len(), |out| {
        for (slot, &m) in out.iter_mut().zip(layer) {
            *slot = local[m as usize];
        }
        Ok(())
    })?;
    Ok(Some((count, bytes, masks)))
}

fn size(lay: &PyReadwriteArray2<u8>, local: &[u8]) -> PyResult<usize> {
    let s = lay.shape();
    if s[0] != s[1] || !lay.is_c_contiguous() || local.len() != 256 {
        return Err(PyValueError::new_err(
            "expected square terrain layer and 256 local material IDs",
        ));
    }
    Ok(s[0])
}

#[pyfunction]
fn surface_photo<'py>(
    py: Python<'py>,
    mut lay: PyReadwriteArray2<'py, u8>,
    local: PyReadonlyArray1<'py, u8>,
    rgb: &Bound<'py, PyAny>,
    ids: [u8; 4],
    hole: u8,
    limits: (i32, f64, i32),
) -> PyResult<Changes<'py>> {
    let local = local.as_slice()?;
    let n = size(&lay, local)?;
    let layer = lay.as_slice_mut()?;
    if !layer.iter().any(|&m| m == ids[0] || m == ids[2]) {
        return Ok(None);
    }
    let rules = Photo {
        ids,
        green: limits.0,
        bright: limits.1,
        grey: limits.2,
    };
    let count = if let Ok(photo) = rgb.extract::<PyReadonlyArray3<u8>>() {
        let image = photo.as_array();
        let (h, w, c) = image.dim();
        py.detach(|| {
            core::apply_photo(layer, n, local, hole, rules, [h, w, c], |y, x, k| {
                i32::from(image[[y, x, k]])
            })
        })
    } else {
        // Preserve NumPy int32 conversion for non-byte inputs. Production
        // photos are u8, including strided views, with no conversion.
        let photo = rgb
            .call_method1("astype", ("int32",))?
            .extract::<PyReadonlyArray3<i32>>()?;
        let image = photo.as_array();
        let (h, w, c) = image.dim();
        py.detach(|| {
            core::apply_photo(layer, n, local, hole, rules, [h, w, c], |y, x, k| {
                image[[y, x, k]]
            })
        })
    }
    .map_err(PyValueError::new_err)?;
    publish(py, layer, local, count, ids.to_vec())
}

#[pyfunction]
fn surface_snow<'py>(
    py: Python<'py>,
    mut lay: PyReadwriteArray2<'py, u8>,
    local: PyReadonlyArray1<'py, u8>,
    look: &Bound<'py, PyAny>,
    origin: (f64, f64, f64),
    step: usize,
    ids: (u8, u8),
    land: Vec<u8>,
    limits: (f64, f64),
) -> PyResult<Changes<'py>> {
    let local = local.as_slice()?;
    let n = size(&lay, local)?;
    let (snow, hole) = ids;
    if local[snow as usize] == hole {
        return Ok(None);
    }
    let mut rules = Winter {
        land: [false; 256],
        snow,
        step,
        min_cover: limits.0,
        min_depth: limits.1,
    };
    for m in land {
        rules.land[m as usize] = true;
    }
    let layer = lay.as_slice_mut()?;
    if !layer.iter().any(|&m| rules.land[m as usize]) {
        return Ok(None);
    }
    if step == 0 {
        return Err(PyValueError::new_err("snow sample step must be positive"));
    }
    let (xs, ys) = core::snow_points(n, step, origin);
    let samples = look.call_method1("sample", (xs.into_pyarray(py), ys.into_pyarray(py)))?;
    let cover = samples.get_item(0)?;
    let depth = samples.get_item(1)?;
    let (count, masks) = match (
        cover.extract::<PyReadonlyArray1<u8>>(),
        depth.extract::<PyReadonlyArray1<u8>>(),
    ) {
        (Ok(c), Ok(d)) if c.is_c_contiguous() && d.is_c_contiguous() && c.shape() == d.shape() => {
            rules.apply(layer, n, c.as_slice()?, d.as_slice()?)
        }
        _ => {
            // Nonstandard sample providers can supply wider or broadcast arrays.
            let np = py.import("numpy")?;
            let pair = np.call_method1("broadcast_arrays", (&cover, &depth))?;
            let values = |i| {
                np.call_method1("asarray", (pair.get_item(i)?, "float64"))?
                    .call_method0("ravel")?
                    .extract::<PyReadonlyArray1<f64>>()
            };
            let (c, d) = (values(0)?, values(1)?);
            rules.apply(layer, n, c.as_slice()?, d.as_slice()?)
        }
    }
    .map_err(PyValueError::new_err)?;
    publish(py, layer, local, count, masks)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SURFACE_PHOTO_ABI", 1)?;
    m.add_function(wrap_pyfunction!(surface_photo, m)?)?;
    m.add_function(wrap_pyfunction!(surface_snow, m)?)
}
