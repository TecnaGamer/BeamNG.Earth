//! Temporary host bridge for the Python server and its OS handles.
use super::{affinity, Obj};
use pyo3::{
    exceptions::{PyException, PyOSError},
    prelude::*,
    types::{PyBool, PyBytes, PyInt, PyList},
};

#[pyclass(frozen, module = "earthfast")]
struct GameAffinity;

fn race<T: Default>(py: Python<'_>, r: PyResult<T>) -> PyResult<T> {
    match r {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Ok(T::default()),
        other => other,
    }
}

#[pymethods]
impl GameAffinity {
    #[staticmethod]
    fn mask(cpus: &Obj<'_>) -> PyResult<u64> {
        let mut m = 0;
        for item in cpus.try_iter()? {
            let c = item?;
            if c.is_instance_of::<PyInt>() {
                // Negative and arbitrarily large integers cannot select a group-zero bit.
                if let Ok(id) = c.extract::<u64>() {
                    m |= affinity::bit(id);
                }
            } else {
                let py = c.py();
                if 0i32.into_pyobject(py)?.le(&c)? && c.lt(64)? {
                    m |= 1i32.into_pyobject(py)?.lshift(&c)?.extract::<u64>()?;
                }
            }
        }
        Ok(m)
    }

    #[staticmethod]
    fn win_set(
        pid: &Obj<'_>,
        cpus: &Obj<'_>,
        os: &Obj<'_>,
        kernel: &Obj<'_>,
        mask: &Obj<'_>,
    ) -> PyResult<usize> {
        let attempt = || -> PyResult<bool> {
            let k = kernel.call0()?;
            let own = pid.is_none() || pid.eq(os.call_method0("getpid")?)?;
            let h = if own {
                k.call_method0("GetCurrentProcess")?
            } else {
                let h = k.call_method1(
                    "OpenProcess",
                    (0x1200, false, pid.py().get_type::<PyInt>().call1((pid,))?),
                )?;
                if !h.is_truthy()? {
                    return Ok(false);
                }
                h
            };
            let result = (|| {
                k.call_method1("SetProcessAffinityMask", (&h, mask.call1((cpus,))?))?
                    .is_truthy()
            })();
            if !own {
                k.call_method1("CloseHandle", (h,))?;
            }
            result
        };
        match attempt() {
            Ok(v) => Ok(usize::from(v)),
            Err(e) if e.is_instance_of::<PyException>(pid.py()) => Ok(0),
            Err(e) => Err(e),
        }
    }

    #[staticmethod]
    fn snapshot<'py>(open: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
        let rows = PyList::empty(open.py());
        let walk = || -> PyResult<()> {
            let handle = open.call0()?;
            if handle.is_none() {
                return Ok(());
            }
            let (step, close): (Obj<'_>, Obj<'_>) = handle.extract()?;
            let result = (|| -> PyResult<()> {
                let mut first = true;
                loop {
                    let v = step.call1((first,))?;
                    if v.is_none() {
                        return Ok(());
                    }
                    rows.append(v)?;
                    first = false;
                }
            })();
            close.call0()?;
            result
        };
        if let Err(e) = walk() {
            if !e.is_instance_of::<PyException>(open.py()) {
                return Err(e);
            }
        }
        Ok(rows)
    }

    #[staticmethod]
    fn windows<'py>(rows: &Obj<'py>, exe: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
        let mut out = vec![];
        for row in rows.try_iter()? {
            let (pid, _, name): (Obj<'_>, Obj<'_>, Obj<'_>) = row?.extract()?;
            if name.call_method0("lower")?.eq(exe)? {
                out.push(pid);
            }
        }
        Ok(out)
    }

    #[staticmethod]
    fn linux<'py>(os: &Obj<'py>, exe: &Obj<'py>, read: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
        let py = os.py();
        let uid = if os.hasattr("getuid")? {
            os.call_method0("getuid")?.extract()?
        } else {
            None
        };
        let mut out = vec![];
        for entry in os.call_method1("listdir", ("/proc",))?.try_iter()? {
            let d = entry?;
            if !d.call_method0("isdigit")?.is_truthy()? {
                continue;
            }
            let path = format!("/proc/{}", d.extract::<String>()?);
            let matched = affinity::linux_game(
                uid,
                || {
                    os.call_method1("stat", (&path,))?
                        .getattr("st_uid")?
                        .extract()
                },
                || {
                    let link = os.call_method1("readlink", (format!("{path}/exe"),))?;
                    os.getattr("path")?
                        .call_method1("basename", (link,))?
                        .eq(exe)
                },
                || {
                    Ok(read
                        .call1((format!("{path}/cmdline"),))?
                        .cast::<PyBytes>()?
                        .as_bytes()
                        .to_vec())
                },
            );
            if race(py, matched)? {
                out.push(py.get_type::<PyInt>().call1((d,))?);
            }
        }
        Ok(out)
    }

    #[staticmethod]
    #[allow(clippy::too_many_arguments)]
    fn pin<'py>(
        cpus: &Obj<'py>,
        windows: bool,
        fast: &Obj<'py>,
        start: &Obj<'py>,
        os: &Obj<'py>,
        list: &Obj<'py>,
        clear: &Obj<'py>,
        write: &Obj<'py>,
    ) -> PyResult<usize> {
        if !cpus.is_truthy()? {
            return Ok(0);
        }
        let py = cpus.py();
        let pids = || list.call0()?.extract::<Vec<Obj<'py>>>();
        if windows {
            return affinity::processes(
                fast.is_truthy()?,
                || {
                    let base = start.call_method1("get", ("split",))?;
                    if base.is_none() {
                        return Ok(false);
                    }
                    let game = base.getattr("game")?;
                    if game.is_none() {
                        return Ok(false);
                    }
                    let set = py.get_type::<pyo3::types::PyFrozenSet>();
                    set.call1((cpus,))?.eq(set.call1((game,))?)
                },
                pids,
                |pid| Ok(clear.call1((pid,))?.is(&PyBool::new(py, true))),
                |pid| write.call1((pid, cpus))?.extract(),
            );
        }
        if !os.hasattr("sched_setaffinity")? {
            return Ok(0);
        }
        affinity::threads(
            pids()?,
            |pid| {
                let path = format!("/proc/{}/task", pid.str()?);
                race(
                    py,
                    os.call_method1("listdir", (path,))
                        .and_then(|v| v.extract::<Vec<Obj<'py>>>()),
                )
            },
            |tid| {
                let id = py.get_type::<PyInt>().call1((tid,))?;
                race(
                    py,
                    os.call_method1("sched_setaffinity", (id, cpus))
                        .map(|_| true),
                )
            },
        )
    }
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GAME_AFFINITY_ABI", 1)?;
    m.add_class::<GameAffinity>()
}
