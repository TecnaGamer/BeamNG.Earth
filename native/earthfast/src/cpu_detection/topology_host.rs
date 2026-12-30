//! Preserve the host's text stream, exact unbounded int semantics, and the
//! two mappings expected by CpuDetection. No second read for sibling groups.
use super::topology::{self, Id, Keys};
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyList},
};
type Obj<'py> = Bound<'py, PyAny>;

fn read_id<'py>(read: &Obj<'py>, path: &Obj<'py>) -> PyResult<Id<Obj<'py>>> {
    let py = read.py();
    let text = read.call1((path,))?;
    let strict = topology::kernel_id(&text.extract::<std::borrow::Cow<'_, str>>()?);
    // Legacy grouping accepts noncanonical decimals, including Unicode,
    // underscores and integers larger than any machine ID.
    let legacy = match strict {
        Some(n) => Some(n.into_pyobject(py)?.into_any()),
        None => match py.get_type::<PyInt>().call1((text,)) {
            Ok(n) => Some(n),
            Err(e) if e.is_instance_of::<PyValueError>(py) => None,
            Err(e) => return Err(e),
        },
    };
    Ok((strict, legacy))
}
fn keys<'py>(read: &Obj<'py>, cpu: i64) -> PyResult<Keys<Obj<'py>>> {
    let py = read.py();
    match topology::core_keys(cpu, |path| {
        read_id(read, &path.into_pyobject(py)?.into_any())
    }) {
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok((None, None))
        }
        other => other,
    }
}
fn group<'py>(topo: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = topo.py();
    let sorted = py.import("builtins")?.getattr("sorted")?;
    let legacy = topo.getattr("legacy").or_else(|e| {
        if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) {
            Ok(py.None().into_bound(py))
        } else {
            Err(e)
        }
    })?;
    let mapping = if legacy.is_none() { topo } else { &legacy };
    let groups = PyDict::new(py);
    for cpu in sorted.call1((mapping,))?.try_iter()? {
        let cpu = cpu?;
        let mut key = mapping.get_item(&cpu)?;
        if key.is_none() {
            // This guess belongs only to the single-class plan. It may
            // coincide with a real core in package zero.
            key = (0, &cpu).into_pyobject(py)?.into_any();
        }
        if let Some(row) = groups.get_item(&key)? {
            row.cast::<PyList>()?.append(cpu)?;
        } else {
            groups.set_item(key, PyList::new(py, [cpu])?)?;
        }
    }
    sorted.call1((groups.items(),))
}

#[pyclass(frozen, module = "earthfast")]
struct CpuTopology;
#[pymethods]
impl CpuTopology {
    #[staticmethod]
    fn read<'py>(path: &Obj<'py>, read: &Obj<'py>) -> PyResult<Id<Obj<'py>>> {
        read_id(read, path)
    }
    #[staticmethod]
    fn keys<'py>(cpu: i64, read: &Obj<'py>) -> PyResult<Keys<Obj<'py>>> {
        keys(read, cpu)
    }
    #[staticmethod]
    fn snapshot<'py>(cpus: &Obj<'py>, read: &Obj<'py>, kind: &Obj<'py>) -> PyResult<Obj<'py>> {
        let strict = kind.call0()?;
        let legacy = PyDict::new(cpus.py());
        strict.setattr("legacy", &legacy)?;
        for cpu in cpus.try_iter()? {
            let cpu = cpu?;
            let (current, old) = keys(read, cpu.extract()?)?;
            strict.set_item(&cpu, current)?;
            legacy.set_item(cpu, old)?;
        }
        Ok(strict)
    }
    #[staticmethod]
    fn group<'py>(topo: &Obj<'py>) -> PyResult<Obj<'py>> {
        group(topo)
    }
    #[staticmethod]
    fn siblings<'py>(cp: &Obj<'py>, usable: &Obj<'py>) -> PyResult<Obj<'py>> {
        if cp.getattr("WIN")?.is_truthy()? {
            return cp.call_method1("_win_cores", (usable,));
        }
        let cpus = if usable.is_none() {
            let py = cp.py();
            let os = cp.getattr("os")?;
            if os.hasattr("sched_getaffinity")? {
                py.import("builtins")?
                    .call_method1("sorted", (os.call_method1("sched_getaffinity", (0,))?,))?
            } else {
                PyList::empty(py).into_any()
            }
        } else {
            usable.clone()
        };
        cp.call_method1("_group", (cp.call_method1("_topology", (cpus,))?,))
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CPU_TOPOLOGY_ABI", 1)?;
    m.add_class::<CpuTopology>()
}
