//! Temporary Python OS and multiprocessing callbacks for worker placement.
use super::{
    worker_tree::{self, Children, Pid},
    Obj,
};
use pyo3::{
    exceptions::{PyIndexError, PyOSError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyList},
};

#[pyclass(frozen, module = "earthfast")]
struct WorkerTree;

fn tasks(os: &Obj<'_>, pid: Pid, cpus: &Obj<'_>) -> PyResult<usize> {
    let py = os.py();
    let tids = match os.call_method1("listdir", (format!("/proc/{pid}/task"),)) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyOSError>(py) => return Ok(0),
        Err(e) => return Err(e),
    };
    let mut n = 0;
    for item in tids.try_iter()? {
        let tid = py.get_type::<PyInt>().call1((item?,))?;
        match os.call_method1("sched_setaffinity", (tid, cpus)) {
            Ok(_) => n += 1,
            Err(e) if e.is_instance_of::<PyOSError>(py) => continue,
            Err(e) => return Err(e),
        }
    }
    Ok(n)
}

#[pymethods]
impl WorkerTree {
    #[staticmethod]
    fn children<'py>(os: &Obj<'py>, read: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
        let py = os.py();
        let out = PyDict::new(py);
        for entry in os.call_method1("listdir", ("/proc",))?.try_iter()? {
            let d = entry?;
            if !d.call_method0("isdigit")?.is_truthy()? {
                continue;
            }
            let path = format!("/proc/{}/stat", d.str()?);
            let text = match read.call1((path,)) {
                Ok(v) => v,
                Err(e)
                    if e.is_instance_of::<PyOSError>(py)
                        || e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyIndexError>(py) =>
                {
                    continue
                }
                Err(e) => return Err(e),
            };
            let Some(parent) = worker_tree::parent(&text.extract::<String>()?) else {
                continue;
            };
            let list = match out.get_item(parent)? {
                Some(v) => v.cast_into::<PyList>()?,
                None => {
                    let ids = PyList::empty(py);
                    out.set_item(parent, &ids)?;
                    ids
                }
            };
            list.append(py.get_type::<PyInt>().call1((d,))?)?;
        }
        Ok(out)
    }

    #[staticmethod]
    #[allow(clippy::too_many_arguments)]
    fn pin(
        cpus: &Obj<'_>,
        root: &Obj<'_>,
        windows: bool,
        os: &Obj<'_>,
        active: &Obj<'_>,
        snapshot: &Obj<'_>,
        children: &Obj<'_>,
        write: &Obj<'_>,
    ) -> PyResult<usize> {
        if !cpus.is_truthy()? || (!windows && !os.hasattr("sched_setaffinity")?) {
            return Ok(0);
        }
        worker_tree::place(
            windows,
            root.extract()?,
            || os.call_method0("getpid")?.extract(),
            || {
                let mut ids = vec![];
                for item in active.call0()?.try_iter()? {
                    let p = item?;
                    if p.getattr("pid")?.is_truthy()? {
                        ids.push(p.getattr("pid")?.extract()?);
                    }
                }
                Ok(ids)
            },
            || {
                if !windows {
                    return children.call0()?.extract();
                }
                let mut kids = Children::new();
                for row in snapshot.call0()?.try_iter()? {
                    let (pid, pp, _): (Pid, Pid, Obj<'_>) = row?.extract()?;
                    kids.entry(pp).or_default().push(pid);
                }
                Ok(kids)
            },
            |pid| {
                if windows {
                    write.call1((pid, cpus))?.extract()
                } else {
                    tasks(os, pid, cpus)
                }
            },
        )
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORKER_TREE_ABI", 1)?;
    m.add_class::<WorkerTree>()
}
