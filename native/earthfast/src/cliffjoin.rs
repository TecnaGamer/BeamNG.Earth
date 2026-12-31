//! Temporary NumPy boundary for the projected mesh channels.
pub mod core;
use numpy::{
    Element, IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyTuple};

#[derive(FromPyObject)]
enum Normals<'py> {
    Double(PyReadonlyArray2<'py, f64>),
    Single(PyReadonlyArray2<'py, f32>),
}

fn rows<'a, T: Element, const N: usize>(a: &'a PyReadonlyArray2<'_, T>) -> PyResult<&'a [[T; N]]> {
    if a.shape()[1] != N || !a.is_c_contiguous() {
        return Err(PyValueError::new_err("invalid cliff mesh channel layout"));
    }
    Ok(a.as_slice()?.as_chunks::<N>().0)
}

fn matrix<T: Element, const N: usize>(
    py: Python<'_>,
    data: Vec<[T; N]>,
) -> PyResult<Bound<'_, PyArray2<T>>> {
    let n = data.len();
    data.into_flattened().into_pyarray(py).reshape([n, N])
}

fn assemble<'py, T: Element + Copy + Send + Sync>(
    py: Python<'py>,
    surface: core::Surface<'_, T>,
    ground: core::Ground<'_>,
    rock: core::Rock<'_>,
) -> PyResult<Bound<'py, PyTuple>> {
    let m = py
        .detach(move || core::join(surface, ground, rock))
        .ok_or_else(|| PyValueError::new_err("inconsistent cliff channels or indices"))?;
    PyTuple::new(
        py,
        [
            matrix(py, m.positions)?.into_any(),
            matrix(py, m.normals)?.into_any(),
            matrix(py, m.tris)?.into_any(),
            matrix(py, m.uvs)?.into_any(),
            matrix(py, m.uvs2)?.into_any(),
            matrix(py, m.tangent_uvs)?.into_any(),
            matrix(py, m.colors)?.into_any(),
            m.tri_materials.into_pyarray(py).into_any(),
        ],
    )
}

type Ids<'py> = PyReadonlyArray1<'py, i64>;
type Channel<'py> = PyReadonlyArray2<'py, f64>;
type Chart<'py> = (
    Ids<'py>,
    Ids<'py>,
    PyReadonlyArray2<'py, i32>,
    Channel<'py>,
    Channel<'py>,
    PyReadonlyArray2<'py, u8>,
);

#[pyfunction]
fn cliff_join<'py>(
    py: Python<'py>,
    positions: Channel<'py>,
    normals: Normals<'py>,
    uv: (Channel<'py>, Channel<'py>, Channel<'py>),
    ground: (Ids<'py>, PyReadonlyArray1<'py, i32>),
    rock: Chart<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let positions = rows(&positions)?;
    let photo = rows(&uv.0)?;
    let detail = rows(&uv.1)?;
    let planar = rows(&uv.2)?;
    let (faces, tail) = ground.1.as_slice()?.as_chunks::<3>();
    if !tail.is_empty() {
        return Err(PyValueError::new_err("incomplete ground triangle"));
    }
    let ground = core::Ground {
        vertices: ground.0.as_slice()?,
        faces,
    };
    let rock = core::Rock {
        source: rock.0.as_slice()?,
        vertices: rock.1.as_slice()?,
        faces: rows(&rock.2)?,
        chart: rows(&rock.3)?,
        fade: rows(&rock.4)?,
        colors: rows(&rock.5)?,
    };
    match normals {
        Normals::Double(a) => assemble(
            py,
            core::Surface {
                positions,
                normals: rows(&a)?,
                photo,
                detail,
                planar,
            },
            ground,
            rock,
        ),
        Normals::Single(a) => assemble(
            py,
            core::Surface {
                positions,
                normals: rows(&a)?,
                photo,
                detail,
                planar,
            },
            ground,
            rock,
        ),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CLIFF_JOIN_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cliff_join, m)?)
}
