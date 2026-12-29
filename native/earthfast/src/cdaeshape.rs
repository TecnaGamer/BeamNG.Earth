//! Assemble the TSShape in one buffer, optionally compress it, then allocate
//! the exact size of the final Python bytes once.
mod core;
use crate::{cdaez, meshparts};
use numpy::PyReadonlyArray1;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

type Draw<'py> = (
    Bound<'py, PyBytes>,
    PyReadonlyArray1<'py, f32>,
    PyReadonlyArray1<'py, f32>,
    usize,
);

fn borrow<'a>(draw: &'a Draw<'_>) -> PyResult<core::Mesh<'a>> {
    let bounds = |a: &PyReadonlyArray1<'_, f32>| -> PyResult<[f32; 3]> {
        a.as_slice()?
            .try_into()
            .map_err(|_| PyValueError::new_err("mesh bounds need three coordinates"))
    };
    Ok(core::Mesh {
        data: draw.0.as_bytes(),
        low: bounds(&draw.1)?,
        high: bounds(&draw.2)?,
        triangles: draw.3,
    })
}

#[pyfunction]
fn cdae_shape<'py>(
    py: Python<'py>,
    levels: Vec<Vec<Draw<'py>>>,
    collisions: Vec<Draw<'py>>,
    sizes: Vec<f64>,
    object_name: &str,
    collision_only: bool,
    materials: Vec<String>,
    version: u32,
    info: &str,
    packed: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    if levels.is_empty()
        || levels.len() != sizes.len()
        || levels.iter().any(Vec::is_empty)
        || (collision_only && (!collisions.is_empty() || levels.len() != 1))
    {
        return Err(PyValueError::new_err("invalid shape levels"));
    }
    let (object_names, slots) = meshparts::mesh_slots(
        object_name,
        levels.iter().map(Vec::len).collect(),
        collisions.len(),
        collision_only,
    );
    let shape = core::Shape {
        object_names,
        slots,
        collision_only,
        sizes,
        materials,
        levels: levels
            .iter()
            .map(|level| level.iter().map(borrow).collect())
            .collect::<PyResult<_>>()?,
        collisions: collisions.iter().map(borrow).collect::<PyResult<_>>()?,
    };
    let (header, body) = py.detach(|| -> PyResult<_> {
        let body = core::body(&shape).map_err(PyValueError::new_err)?;
        let body = if packed {
            zstd::bulk::compress(&body, cdaez::LEVEL)
                .map_err(|e| PyValueError::new_err(format!("zstd: {e}")))?
        } else {
            body
        };
        let header = core::header(&shape.object_names, version, info, packed, body.len())
            .map_err(PyValueError::new_err)?;
        Ok((header, body))
    })?;
    PyBytes::new_with(py, header.len() + body.len(), |out| {
        let (h, b) = out.split_at_mut(header.len());
        h.copy_from_slice(&header);
        b.copy_from_slice(&body);
        Ok(())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CDAE_SHAPE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cdae_shape, m)?)
}
