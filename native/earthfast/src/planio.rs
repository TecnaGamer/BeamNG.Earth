//! Packing and reconstruction of the road plan arrays shared by the NPZ
//! cache and road stages. NumPy still owns concatenation (including dtype
//! and stride rules) and the backing allocation of every returned view.
mod core;
use core::Rows;
use numpy::{PyArray1, PyReadonlyArray1, PyUntypedArray, PyUntypedArrayMethods};
use pyo3::{
    exceptions::{PyStopIteration, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyList, PySlice, PyTuple},
};

#[pyfunction]
fn plan_cache_pack<'py>(
    arrays: &Bound<'py, PyDict>,
    group: &str,
    items: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let py = arrays.py();
    let np = py.import("numpy")?;
    let mut lengths = Vec::new();
    let values = PyList::empty(py);
    let mut first: Option<(Bound<'py, numpy::PyArrayDescr>, Vec<usize>)> = None;
    let mut mixed = false;
    for item in items.try_iter()? {
        let x = item?;
        let a = if x.is_exact_instance_of::<PyUntypedArray>() {
            x
        } else {
            np.call_method1("asarray", (x,))?
        };
        let array = a.cast::<PyUntypedArray>()?;
        let n = a.len()?;
        lengths.push(n as i64);
        if let Some((ref dtype, ref shape)) = first {
            let d = array.dtype();
            mixed |= &array.shape()[1..] != shape
                || (!d.is(dtype) && !d.getattr("str")?.eq(dtype.getattr("str")?)?);
        } else {
            first = Some((array.dtype(), array.shape()[1..].to_vec()));
        }
        values.append(a)?;
    }
    arrays.set_item(format!("{group}_n"), PyArray1::from_slice(py, &lengths))?;
    if mixed {
        return Err(PyValueError::new_err(format!(
            "plancache: mixed arrays in {group}"
        )));
    }
    if !values.is_empty() {
        arrays.set_item(group, np.call_method1("concatenate", (values,))?)?;
    }
    Ok(())
}

struct Group<'py> {
    rows: Rows,
    data: Bound<'py, PyAny>,
}
impl<'py> Group<'py> {
    fn read(
        f: &Bound<'py, PyAny>,
        group: &str,
        optional: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Self> {
        let key = format!("{group}_n");
        let empty = || Self {
            rows: Rows::default(),
            data: f.py().None().into_bound(f.py()),
        };
        if let Some(names) = optional {
            if !names.contains(&key)? {
                return Ok(empty());
            }
        }
        let lengths = f.get_item(&key)?;
        if lengths.len()? == 0 {
            return Ok(empty());
        }
        let data = f.get_item(group)?;
        // Do not retain a borrowed NumPy slice over any callback into Python.
        let rows = if let Ok(view) = lengths.extract::<PyReadonlyArray1<'_, i64>>() {
            Rows::new(view.as_array().iter().copied())
        } else {
            Rows::new(lengths.extract::<Vec<i64>>()?.into_iter())
        };
        Ok(Self { rows, data })
    }
    fn next(&mut self) -> PyResult<Bound<'py, PyAny>> {
        let (begin, end) = self
            .rows
            .next()
            .ok_or_else(|| PyStopIteration::new_err(()))?;
        // PySlice::new in PyO3 0.30.1 leaves owned integer references behind.
        // Call the type so both index arguments are released after each view.
        let slice = self.data.py().get_type::<PySlice>().call1((begin, end))?;
        self.data.get_item(slice)
    }
}

#[pyfunction]
fn plan_cache_split<'py>(f: &Bound<'py, PyAny>, group: &str) -> PyResult<Bound<'py, PyList>> {
    let mut column = Group::read(f, group, None)?;
    let result = PyList::empty(f.py());
    for _ in 0..column.rows.len() {
        result.append(column.next()?)?;
    }
    Ok(result)
}

fn flag(meta: &Bound<'_, PyDict>, name: &str) -> PyResult<bool> {
    meta.get_item(name)?.map_or(Ok(false), |v| v.is_truthy())
}

// The dictionary insertion order is part of the JSON inside the NPZ.
// The earlier road stage has no portal decisions or open_tunnel field.
#[pyfunction]
fn plan_cache_meta<'py>(plans: &Bound<'py, PyAny>, stage: bool) -> PyResult<Bound<'py, PyList>> {
    let py = plans.py();
    let out = PyList::empty(py);
    let int = py.get_type::<PyInt>();
    let float = py.get_type::<pyo3::types::PyFloat>();
    let list = py.get_type::<PyList>();
    for item in plans.try_iter()? {
        let (fid, p): (Bound<'_, PyAny>, Bound<'_, PyAny>) = item?.extract()?;
        let attr = |key: &str| match p.getattr(key) {
            Ok(v) => Ok(Some(v)),
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => Ok(None),
            Err(e) => Err(e),
        };
        let enabled = |key: &str| attr(key)?.map_or(Ok(false), |x| x.is_truthy());
        let row = PyDict::new(py);
        row.set_item("fid", fid)?;
        row.set_item("half", p.getattr("half")?)?;
        row.set_item("abut", list.call1((p.getattr("abut")?,))?)?;
        row.set_item("road_half", p.getattr("road_half")?)?;
        row.set_item("rid", int.call1((p.getattr("rid")?,))?)?;
        if let Some(rank) = attr("rank")? {
            row.set_item("rank", int.call1((rank,))?)?;
        } else {
            row.set_item("rank", -1)?;
        }
        row.set_item("max_wall", float.call1((p.getattr("max_wall")?,))?)?;
        row.set_item("cut", !p.getattr("cut")?.is_none())?;
        row.set_item("bank", attr("bank")?.is_some_and(|v| !v.is_none()))?;
        row.set_item("steep", enabled("steep")?)?;
        if !stage {
            row.set_item("open_tunnel", enabled("open_tunnel")?)?;
            for key in ["tunnel_ramp", "tunnel_mouth"] {
                if enabled(key)? {
                    row.set_item(key, true)?;
                }
            }
        }
        if enabled("surface_width")? {
            row.set_item("surface_width", true)?;
        }
        row.set_item("widen", attr("widen")?.is_some_and(|v| !v.is_none()))?;
        out.append(row)?;
    }
    Ok(out)
}

#[pyfunction]
fn plan_cache_restore<'py>(
    meta: &Bound<'py, PyAny>,
    f: &Bound<'py, PyAny>,
    prefix: &str,
    stage: bool,
    plan: &Bound<'py, PyAny>,
    set_widen: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = f.py();
    let files = if stage {
        f.clone()
    } else {
        f.getattr("files")?
    };
    let read = |suffix: &str, optional: bool| {
        Group::read(
            f,
            &format!("{prefix}{suffix}"),
            (stage || optional).then_some(&files),
        )
    };
    let mut xy = read("p", false)?;
    let mut z = read("z", false)?;
    let mut cut = read("c", false)?;
    let mut bank = read("b", true)?;
    let mut widen = read("w", true)?;
    let result = PyList::empty(py);
    let int = py.get_type::<PyInt>();
    let tuple = py.get_type::<PyTuple>();
    // Consume optional columns only when the matching metadata says so.
    // Construct each plan directly, without materializing five view lists.
    for row in meta.try_iter()?.take(xy.rows.len().min(z.rows.len())) {
        let row = row?;
        let m = row.cast::<PyDict>()?;
        let abut = tuple.call1((row.get_item("abut")?,))?;
        let walls = if row.get_item("cut")?.is_truthy()? {
            Some(cut.next()?)
        } else {
            None
        };
        let p = plan.call1((
            xy.next()?,
            z.next()?,
            row.get_item("half")?,
            abut,
            walls,
            row.get_item("road_half")?,
        ))?;
        p.setattr("rid", row.get_item("rid")?)?;
        p.setattr("max_wall", row.get_item("max_wall")?)?;
        if let Some(rank) = m.get_item("rank")? {
            p.setattr("rank", int.call1((rank,))?)?;
        } else {
            p.setattr("rank", -1)?;
        }
        p.setattr("steep", flag(m, "steep")?)?;
        p.setattr("surface_width", flag(m, "surface_width")?)?;
        if !stage {
            p.setattr("open_tunnel", flag(m, "open_tunnel")?)?;
            p.setattr("tunnel_ramp", flag(m, "tunnel_ramp")?)?;
            p.setattr("tunnel_mouth", flag(m, "tunnel_mouth")?)?;
        }
        let slopes = if flag(m, "bank")? {
            Some(bank.next()?)
        } else {
            None
        };
        p.setattr("bank", slopes)?;
        if flag(m, "widen")? {
            set_widen.call1((&p, widen.next()?))?;
        }
        result.append((row.get_item("fid")?, p))?;
    }
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLAN_CACHE_IO_ABI", 2)?;
    m.add_function(wrap_pyfunction!(plan_cache_meta, m)?)?;
    m.add_function(wrap_pyfunction!(plan_cache_pack, m)?)?;
    m.add_function(wrap_pyfunction!(plan_cache_split, m)?)?;
    m.add_function(wrap_pyfunction!(plan_cache_restore, m)?)?;
    Ok(())
}
