//! Temporary NumPy adapter. All model lookups finish before assembly.
use earth_launcher::vehicle::{self, Error, Part, Pose, XYZ};
use numpy::{IntoPyArray, PyArray2, PyArrayMethods, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*};

#[pyfunction]
fn vehicle_material(name: &str, known: bool) -> String {
    vehicle::material(name, known).to_owned()
}

type Placement = (XYZ, XYZ, f64);

#[pyfunction]
fn vehicle_pose(position: XYZ, scale: XYZ, rotation: XYZ, hub: Option<XYZ>) -> Option<Placement> {
    Pose::new(position, scale, rotation, hub).map(|p| (p.translation, p.scale, p.direction))
}

type Input<'py> = (
    Placement,
    PyReadonlyArray2<'py, f64>,
    PyReadonlyArray2<'py, f64>,
);
type Array<'py> = Bound<'py, PyArray2<f64>>;
type Output<'py> = (Array<'py>, Array<'py>, Option<Array<'py>>);
type Assembly<'py> = (Vec<Vec<Output<'py>>>, f64, f64, [[f64; 2]; 2]);

fn points<'a>(a: &'a PyReadonlyArray2<'_, f64>) -> PyResult<&'a [XYZ]> {
    if !a.is_c_contiguous() || a.shape()[1] != 3 {
        return Err(PyValueError::new_err("invalid vehicle part layout"));
    }
    Ok(a.as_slice()?.as_chunks::<3>().0)
}
fn parts<'a>(group: &'a [Input<'_>]) -> PyResult<Vec<Part<'a>>> {
    group
        .iter()
        .map(|&((translation, scale, direction), ref p, ref n)| {
            Ok(Part {
                pose: Pose {
                    translation,
                    scale,
                    direction,
                },
                positions: points(p)?,
                normals: points(n)?,
            })
        })
        .collect()
}
fn matrix(py: Python<'_>, values: Vec<XYZ>) -> PyResult<Array<'_>> {
    let len = values.len();
    values.into_flattened().into_pyarray(py).reshape([len, 3])
}

#[pyfunction]
fn vehicle_assemble<'py>(
    py: Python<'py>,
    body: Vec<Input<'py>>,
    front: Vec<Input<'py>>,
    rear: Vec<Input<'py>>,
    hubs: [Option<XYZ>; 2],
) -> PyResult<Assembly<'py>> {
    let [Some(front_hub), Some(rear_hub)] = hubs else {
        return Err(PyValueError::new_err("incomplete body"));
    };
    let (b, f, r) = (parts(&body)?, parts(&front)?, parts(&rear)?);
    let car = py
        .detach(|| vehicle::assemble([&b, &f, &r], [front_hub, rear_hub]))
        .map_err(|err| match err {
            Error::Incomplete => PyValueError::new_err("incomplete body"),
            Error::Dimensions(size) => PyValueError::new_err(("implausible dimensions", size)),
            Error::Wheels => PyValueError::new_err("wheel geometry out of range"),
            Error::EmptyWheel => PyValueError::new_err(
                "zero-size array to reduction operation maximum which has no identity",
            ),
            Error::Empty => PyValueError::new_err(
                "zero-size array to reduction operation minimum which has no identity",
            ),
        })?;
    let mut out = Vec::with_capacity(3);
    for group in car.groups {
        let mut meshes = Vec::with_capacity(group.len());
        for mesh in group {
            meshes.push((
                matrix(py, mesh.positions)?,
                matrix(py, mesh.normals)?,
                mesh.mounted.map(|p| matrix(py, p)).transpose()?,
            ));
        }
        out.push(meshes);
    }
    Ok((out, car.length, car.width, car.wheels))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEHICLE_PARTS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(vehicle_material, m)?)?;
    m.add_function(wrap_pyfunction!(vehicle_pose, m)?)?;
    m.add_function(wrap_pyfunction!(vehicle_assemble, m)?)?;
    Ok(())
}
