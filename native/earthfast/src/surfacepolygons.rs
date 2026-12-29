//! Resolve map attributes once per cell and paint projected outer rings
//! directly on a private material grid using the existing Pillow rasterizer.
mod core;

use self::core::{Projection, Rule};
use crate::paintlist::pil;
use numpy::{ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    prelude::*,
    types::PyList,
};

// Numeric views borrow NumPy's fixed-width Unicode columns. Mixed object
// columns keep Python's own truth and string conversions.
enum Column<'py> {
    Unicode(PyReadonlyArray2<'py, u32>),
    Objects(Bound<'py, PyList>),
}
impl<'py> Column<'py> {
    fn new(c: &Bound<'py, PyAny>) -> PyResult<Self> {
        if let Ok(values) = c.cast::<PyList>() {
            Ok(Self::Objects(values.clone()))
        } else {
            Ok(Self::Unicode(c.extract()?))
        }
    }

    fn len(&self) -> usize {
        match self {
            Self::Unicode(data) => data.as_array().nrows(),
            Self::Objects(data) => data.len(),
        }
    }

    fn read(&self, index: usize, text: &mut String) -> PyResult<()> {
        text.clear();
        match self {
            Self::Unicode(data) => {
                for &code in data.as_array().row(index) {
                    text.push(char::from_u32(code).unwrap_or(char::REPLACEMENT_CHARACTER));
                }
                text.truncate(text.trim_end_matches('\0').len());
            }
            Self::Objects(data) => {
                let value = data.get_item(index)?;
                if value.is_truthy()? {
                    text.push_str(&value.str()?.to_string_lossy());
                }
            }
        }
        Ok(())
    }
}

/// Caller supplies ordered groups (one per material) and allowed subtypes
/// or surfaces. Parking uses a blacklist, both golf qualifiers are optional.
#[pyfunction]
#[pyo3(signature=(rule, classes, details, groups, qualifiers))]
fn surface_selection<'py>(
    py: Python<'py>,
    rule: &str,
    classes: Option<&Bound<'py, PyAny>>,
    details: Option<&Bound<'py, PyAny>>,
    groups: Vec<Vec<String>>,
    qualifiers: Vec<String>,
) -> PyResult<Option<Bound<'py, PyArray1<u8>>>> {
    let rule = match rule {
        "class" => Rule::Class,
        "golf" => Rule::Golf,
        "parking" => Rule::Parking,
        "plaza" => Rule::Plaza,
        "grass" => Rule::Grass,
        _ => return Err(PyValueError::new_err("unknown surface selection")),
    };
    if classes.is_none() && (rule != Rule::Grass || details.is_none())
        || rule == Rule::Plaza && details.is_none()
    {
        return Ok(None);
    }
    let classes = classes.map(Column::new).transpose()?;
    let details = details.map(Column::new).transpose()?;
    let n = classes.as_ref().or(details.as_ref()).map_or(0, Column::len);
    if groups.len() > u8::MAX as usize || details.as_ref().is_some_and(|d| d.len() != n) {
        return Err(PyValueError::new_err("invalid surface columns"));
    }
    let (mut class, mut detail) = (String::new(), String::new());
    let mut levels = Vec::with_capacity(n);
    for i in 0..n {
        if let Some(c) = &classes {
            c.read(i, &mut class)?;
        }
        if let Some(d) = &details {
            d.read(i, &mut detail)?;
        }
        levels.push(rule.layer(&class, &detail, &groups, &qualifiers));
    }
    Ok(Some(levels.into_pyarray(py)))
}

/// Group row indices rather than the geometry, retaining layer, cell, row
/// and part order. Features.parts is the map provider's geometry boundary.
fn outer_rings<'py>(
    py: Python<'py>,
    features: &Bound<'py, PyAny>,
    select: &Bound<'py, PyAny>,
    layers: usize,
    ground: Option<u8>,
    mut visit: impl FnMut(usize, Bound<'py, PyAny>) -> PyResult<()>,
) -> PyResult<()> {
    let numpy = py.import("numpy")?;
    let asarray = numpy.getattr("asarray")?;
    let mut cells = Vec::new();
    let mut rows = vec![Vec::new(); layers];
    for f in features.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let selection = match ground {
            Some(g) => select.call1((&f, g))?,
            None => select.call1((&f,))?,
        };
        if selection.is_none() {
            continue;
        }
        let levels = asarray.call1((selection, "uint8"))?;
        let levels = levels.extract::<PyReadonlyArray1<u8>>()?;
        let kind = asarray.call1((f.getattr("kind")?, "uint8"))?;
        let kind = kind.extract::<PyReadonlyArray1<u8>>()?;
        let (levels, kind) = (levels.as_array(), kind.as_array());
        if levels.len() != kind.len() {
            return Err(PyValueError::new_err("surface selection size mismatch"));
        }
        for (i, (&level, &k)) in levels.iter().zip(kind).enumerate() {
            if k == 3 && level != 0 {
                let layer = rows
                    .get_mut(level as usize - 1)
                    .ok_or_else(|| PyValueError::new_err("unknown material layer"))?;
                layer.push((cells.len(), i));
            }
        }
        cells.push(f);
    }
    for (layer, selected) in rows.into_iter().enumerate() {
        for (cell, index) in selected {
            let parts = cells[cell].call_method1("parts", (index,))?;
            for part in parts.try_iter()? {
                let part = part?;
                if part.len()? != 0 {
                    visit(layer, asarray.call1((part.get_item(0)?, "float64"))?)?;
                }
            }
        }
    }
    Ok(())
}

#[pyfunction]
fn surface_outer_rings<'py>(
    py: Python<'py>,
    features: &Bound<'py, PyAny>,
    select: &Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let mut rings = Vec::new();
    outer_rings(py, features, select, 1, None, |_, ring| {
        if ring.len()? >= 3 {
            rings.push(ring);
        }
        Ok(())
    })?;
    Ok(rings)
}

#[pyfunction(signature=(idx, affine, features, select, materials, pitch=None))]
fn surface_polygons<'py>(
    py: Python<'py>,
    idx: PyReadonlyArray2<'py, u8>,
    affine: (PyReadonlyArray2<'py, f64>, f64, f64),
    features: &Bound<'py, PyAny>,
    select: &Bound<'py, PyAny>,
    materials: Vec<u8>,
    pitch: Option<(Bound<'py, PyAny>, [u8; 2], [u8; 2])>,
) -> PyResult<Option<Bound<'py, PyArray2<u8>>>> {
    let (coef, lon0, lat0) = affine;
    let coef = coef.as_array();
    if coef.dim() != (3, 2) || materials.is_empty() || materials.len() > u8::MAX as usize {
        return Err(PyValueError::new_err("invalid polygon layer parameters"));
    }
    let projection = Projection {
        coef: std::array::from_fn(|i| [coef[[i, 0]], coef[[i, 1]]]),
        lon0,
        lat0,
    };
    let idx = idx.as_array();
    let (h, w) = idx.dim();
    let mut output: Option<Vec<u8>> = None;
    let mut pixels = Vec::new();
    let mut paint = |selector: &Bound<'py, PyAny>, materials: &[u8], ground: Option<u8>| {
        outer_rings(
            py,
            features,
            selector,
            materials.len(),
            ground,
            |layer, ring| {
                let ring = ring.extract::<PyReadonlyArray2<f64>>()?;
                let ring = ring.as_array();
                if ring.ncols() < 2 {
                    return Err(PyValueError::new_err("expected lon/lat pairs"));
                }
                if ring.nrows() == 0 {
                    return Err(PyValueError::new_err(
                        "zero-size array to reduction operation maximum which has no identity",
                    ));
                }
                if !projection.project(
                    ring.rows().into_iter().map(|r| (r[0], r[1])),
                    w,
                    h,
                    &mut pixels,
                ) {
                    return Ok(());
                }
                if pixels.len() < 2 {
                    return Err(PyTypeError::new_err(
                        "coordinate list must contain at least 2 coordinates",
                    ));
                }
                let px = output.get_or_insert_with(|| idx.iter().copied().collect());
                pil::polygon(
                    &mut pil::Canvas {
                        px,
                        w: w as i32,
                        h: h as i32,
                    },
                    &pixels,
                    materials[layer],
                );
                Ok(())
            },
        )
    };
    paint(select, &materials, None)?;
    // A marked hard court wins over overlapping turf. Keep the same output buffer for all passes.
    if let Some((mask, grounds, surfaces)) = pitch {
        for (ground, surface) in grounds.into_iter().zip(surfaces) {
            paint(&mask, &[surface], Some(ground))?;
        }
    }
    Ok(output.map(|v| {
        Array2::from_shape_vec((h, w), v)
            .expect("grid size")
            .into_pyarray(py)
    }))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SURFACE_POLYGON_ABI", 2)?;
    m.add_function(wrap_pyfunction!(surface_selection, m)?)?;
    m.add_function(wrap_pyfunction!(surface_polygons, m)?)?;
    m.add_function(wrap_pyfunction!(surface_outer_rings, m)?)?;
    Ok(())
}
