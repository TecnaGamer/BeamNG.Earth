//! The helper keeps its pending jobs and successful publications across polls.
//! Retain Python's ordered container semantics and the server's worker protocol.
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::*,
    IntoPyObjectExt,
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn sh_main(cx: &Ctx<'_>) -> PyResult<()> {
    let py = cx.py();
    let cli = cx.getattr("argparse")?;
    let kw = PyDict::new(py);
    kw.set_item("description", cx.getattr("__doc__")?)?;
    kw.set_item(
        "formatter_class",
        cli.getattr("RawDescriptionHelpFormatter")?,
    )?;
    let parser = cli.getattr("ArgumentParser")?.call((), Some(&kw))?;
    for (key, help) in [
        (
            "--share-dir",
            "the plugin's folder (Resources/Server/BeamNGEarth)",
        ),
        (
            "--cache",
            "this helper's own cache folder (the map data, DEM, its plans)",
        ),
    ] {
        let kw = PyDict::new(py);
        kw.set_item("required", true)?;
        kw.set_item("help", help)?;
        parser.call_method("add_argument", (key,), Some(&kw))?;
    }
    let kw = PyDict::new(py);
    kw.set_item("type", py.get_type::<PyInt>())?;
    let cpus = cx.getattr("os")?.call_method0("cpu_count")?;
    let workers = if cpus.is_truthy()? {
        cpus.floor_div(2)?
    } else {
        1i32.into_bound_py_any(py)?
    };
    kw.set_item(
        "default",
        py.import("builtins")?.call_method1("max", (1, workers))?,
    )?;
    parser.call_method("add_argument", ("--procs",), Some(&kw))?;
    let opts = parser.call_method0("parse_args")?;
    cx.getattr("serverlog")?
        .call_method1("configure", (cx.getattr("logging")?.getattr("INFO")?,))?;
    match cx.call_method1("run", (opts,)) {
        Ok(_) => {
            cx.getattr("serverlog")?.call_method0("shutdown")?;
            Ok(())
        }
        Err(error) => {
            // Allow logging callbacks to observe the active exception, as in a finally clause.
            cx.call_method1("_sh_shutdown_error", (error.value(py),))?;
            Err(error)
        }
    }
}

#[pyfunction]
pub(super) fn sh_prepare_env<'py>(cx: &Ctx<'py>, environ: &Obj<'py>) -> PyResult<Obj<'py>> {
    let experimental = cx.py().import("experimental")?;
    let env = if environ.is_none() {
        cx.getattr("os")?.getattr("environ")?
    } else {
        environ.clone()
    };
    // Only globally shareable sources are valid, even with local height data enabled.
    for name in ["BNE_ROADZ_HK", "BNE_HKDTM", "BNE_ROADZ_TLM"] {
        env.set_item(name, "off")?;
    }
    experimental.call_method1("apply_defaults", (&env,))?;
    Ok(env)
}

#[pyfunction]
pub(super) fn sh_set_namespace<'py>(cx: &Ctx<'py>, cache: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let revisit = py.import("revisit")?;
    revisit.setattr("CACHE_DIR", cache)?;
    let env = cx.getattr("os")?.getattr("environ")?;
    env.call_method1("pop", (revisit.getattr("NS_ENV")?, py.None()))?;
    let ns = revisit.call_method1("namespace", (cache,))?;
    let value = revisit.call_method1("namespace_value", (&ns,))?;
    env.set_item(revisit.getattr("NS_ENV")?, value)?;
    Ok(ns)
}

fn spool<'py>(cx: &Ctx<'py>, args: &Obj<'py>, name: &str) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let p = cx.getattr("os")?.getattr("path")?.call_method1(
        "join",
        (args.getattr("share_dir")?, "spool", format!("{name}.json")),
    )?;
    let obj = cx.call_method1("_read", (p,))?;
    if obj.is_truthy()? {
        let rows = obj.call_method1("get", (name,))?;
        if rows.is_truthy()? {
            return Ok(rows);
        }
    }
    Ok(PyList::empty(py).into_any())
}

fn numeric(x: &Obj<'_>) -> bool {
    x.is_instance_of::<PyInt>() || x.is_instance_of::<PyFloat>()
}

// Ask the first usable position for an expectation. A missing top-level
// release postpones the whole iteration, including polling pending results.
fn expectation<'py>(
    cx: &Ctx<'py>,
    pool: &Obj<'py>,
    players: &Obj<'py>,
) -> PyResult<Option<[Obj<'py>; 2]>> {
    for row in players.try_iter()? {
        let p = row?;
        if !p.is_instance_of::<PyDict>()
            || !numeric(&p.call_method1("get", ("lat",))?)
            || !numeric(&p.call_method1("get", ("lon",))?)
        {
            continue;
        }
        let coords = (p.get_item("lat")?, p.get_item("lon")?);
        let got = pool.call_method1("apply", (cx.getattr("_expect")?, coords))?;
        if !got.is_truthy()? {
            return Ok(None);
        }
        let versions = got.get_item(1)?;
        if versions.is_truthy()? {
            for value in versions.call_method0("values")?.try_iter()? {
                if value?.is_none() {
                    return Ok(None);
                }
            }
        }
        return Ok(Some(unpack(&got)?));
    }
    Ok(None)
}

fn unpack<'py, const N: usize>(v: &Obj<'py>) -> PyResult<[Obj<'py>; N]> {
    let mut it = v.try_iter()?;
    let mut values = Vec::with_capacity(N);
    for i in 0..N {
        values.push(it.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!(
                "not enough values to unpack (expected {N}, got {i})"
            ))
        })?);
    }
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(format!(
            "too many values to unpack (expected {N})"
        )));
    }
    Ok(values.try_into().unwrap())
}

fn key<'py>(sig: &Obj<'py>, cell: &Obj<'py>) -> PyResult<Obj<'py>> {
    PyString::new(sig.py(), "plans/{}/{}_{}_{}").call_method1(
        "format",
        (sig, cell.get_item(0)?, cell.get_item(1)?, cell.get_item(2)?),
    )
}

// The callback is synchronous, but the host may retain it past the poll.
// Give it owned references instead of borrowing the scheduler stack.
#[pyclass(frozen, module = "earthfast")]
struct Have {
    code: Py<PyAny>,
    sig: Py<PyAny>,
    args: Py<PyAny>,
    path: Py<PyAny>,
    mp: Py<PyModule>,
    pending: Py<PyDict>,
    done: Py<PySet>,
}

#[pymethods]
impl Have {
    fn __call__<'py>(&self, cell: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = cell.py();
        let name = key(self.sig.bind(py), cell)?;
        let id = self
            .mp
            .bind(py)
            .call_method1("item_id", (self.code.bind(py), name))?;
        if self.done.bind(py).contains(cell)? || self.pending.bind(py).contains(cell)? {
            return true.into_bound_py_any(py);
        }
        let path = self.path.bind(py);
        let dir = self.args.bind(py).getattr("share_dir")?;
        let prefix = id.get_item(PySlice::new(py, 0, 2, 1))?;
        path.call_method1(
            "exists",
            (path.call_method1("join", (dir, "store", prefix, id))?,),
        )
    }
}

struct Scheduler<'py> {
    cx: Ctx<'py>,
    args: Obj<'py>,
    pool: Obj<'py>,
    ns: Obj<'py>,
    mp: Ctx<'py>,
    revisit: Ctx<'py>,
    pc: Ctx<'py>,
    chunk: Obj<'py>,
    pending: Bound<'py, PyDict>,
    done: Bound<'py, PySet>,
    last: Obj<'py>,
    seconds: Obj<'py>,
    stored: u64,
    failed: u64,
}
impl<'py> Scheduler<'py> {
    fn tick(
        &mut self,
        players: Obj<'py>,
        misses: Obj<'py>,
        sig: Obj<'py>,
        versions: Obj<'py>,
        plans_code: &Obj<'py>,
    ) -> PyResult<()> {
        let cx = &self.cx;
        let py = cx.py();
        let os = cx.getattr("os")?;
        let path = os.getattr("path")?;
        let run = os
            .getattr("environ")?
            .call_method1("get", (self.pc.getattr("RUN_ENV")?,))?;
        let run = if run.is_truthy()? {
            run
        } else {
            "helper".into_bound_py_any(py)?
        };
        let folder = path.call_method1("join", (self.args.getattr("cache")?, "plans", run))?;
        let kw = PyDict::new(py);
        kw.set_item("versions", &versions)?;
        let pc = self
            .pc
            .call_method("PlanCache", (folder, &sig), Some(&kw))?;
        pc.setattr(
            "persist",
            (
                self.args.getattr("cache")?,
                (self.pc.getattr("FRAMES")?, &sig, &versions),
            ),
        )?;
        let code = plans_code.call1((&self.mp, &pc))?;
        if self.revisit.call_method0("namespace")?.ne(&self.ns)? {
            let actual = self.revisit.call_method0("namespace")?;
            let msg = PyString::new(py, "helper: revisit namespace {} is not the run's {}")
                .call_method1("format", (actual, &self.ns))?;
            return Err(PyRuntimeError::new_err(msg.unbind()));
        }
        let have = Py::new(
            py,
            Have {
                code: code.clone().unbind(),
                sig: sig.clone().unbind(),
                args: self.args.clone().unbind(),
                path: path.unbind(),
                mp: self.mp.clone().unbind(),
                pending: self.pending.clone().unbind(),
                done: self.done.clone().unbind(),
            },
        )?;
        let todo = cx.call_method1("wanted_cells", (&players, misses, &code, have, &sig))?;
        let free = self
            .args
            .getattr("procs")?
            .mul(2)?
            .sub(self.pending.len())?;
        let stop = if free.gt(0)? {
            free
        } else {
            0.into_bound_py_any(py)?
        };
        let selection = py.get_type::<PySlice>().call1((stop,))?;
        for entry in todo.get_item(selection)?.try_iter()? {
            let [_, cell] = unpack(&entry?)?;
            let job = self
                .pool
                .call_method1("apply_async", (cx.getattr("_plan")?, (&cell,)))?;
            self.pending.set_item(cell, job)?;
        }
        // Collect first. A ready() exception must leave the pending queue intact.
        let mut ready = Vec::new();
        for (cell, job) in self.pending.iter() {
            if job.call_method0("ready")?.is_truthy()? {
                ready.push(cell);
            }
        }
        for cell in ready {
            let job = self.pending.call_method1("pop", (&cell,))?;
            let [_, duration, ok] = unpack(&job.call_method0("get")?)?;
            self.seconds = self.seconds.add(duration)?;
            let kept = if ok.is_truthy()? {
                pc.call_method1("_kept", (&cell,))?
            } else {
                py.None().into_bound(py)
            };
            if kept.is_none() {
                self.failed += 1;
                continue;
            }
            let k = key(&sig, &cell)?;
            let dir = self.args.getattr("share_dir")?;
            let id = self.mp.call_method1("item_id", (&code, &k))?;
            cx.call_method1(
                "store_put",
                (dir, id, k, &code, kept.call_method0("read")?, &self.chunk),
            )?;
            self.done.add(cell)?;
            self.stored += 1;
        }
        let now = cx.getattr("time")?.call_method0("monotonic")?;
        if now.sub(&self.last)?.gt(30)? {
            self.last = now;
            let mut mine = 0usize;
            for row in players.try_iter()? {
                let codes = row?.call_method1("get", ("codes",))?;
                let plans = if codes.is_truthy()? {
                    codes.call_method1("get", ("plans",))?
                } else {
                    py.None().into_bound(py)
                };
                if plans.eq(&code)? {
                    mine += 1;
                }
            }
            cx.getattr("log")?.call_method1("info",(
                "helper: %d players (%d with our code %s), %d cells to plan, %d planning, %d stored (%.0f CPU-s), %d failed",
                players.len()?,mine,code,todo.len()?,self.pending.len(),self.stored,&self.seconds,self.failed
            ))?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(super) fn sh_run<'py>(cx: &Ctx<'py>, args: &Obj<'py>, plans_code: &Obj<'py>) -> PyResult<()> {
    // These switches must precede every planning import, including the
    // first import in a spawned worker.
    cx.call_method0("prepare_env")?;
    let py = cx.py();
    let os = cx.getattr("os")?;
    let kw = PyDict::new(py);
    kw.set_item("exist_ok", true)?;
    os.call_method("makedirs", (args.getattr("cache")?,), Some(&kw))?;
    let ns = cx.call_method1("set_namespace", (args.getattr("cache")?,))?;
    let mp = py.import("mpshare")?;
    let pc = py.import("plancache")?;
    let revisit = py.import("revisit")?;
    if mp
        .call_method1("out_dir", (args.getattr("cache")?, &ns))?
        .is_none()
    {
        cx.getattr("log")?.call_method1("error",(
            "helper: the decision archive is on (%s %s): its plans are never shared; not planning",
            revisit.getattr("NS_ENV")?,revisit.call_method1("namespace_value",(ns,))?
        ))?;
        return Ok(());
    }
    let release = py
        .import("overturepick")?
        .call_method1("choose_for_process", (args.getattr("cache")?,))?;
    cx.getattr("log")?
        .call_method1("info", ("helper: Overture release %s", release))?;
    pc.call_method1("start_run", (args.getattr("cache")?,))?;
    py.import("pagesdata")?
        .call_method1("ensure_session", (args.getattr("cache")?,))?;
    os.getattr("environ")?
        .call_method1("setdefault", ("BNE_LIDAR_GAPS_WAIT", "120"))?;
    py.import("earthd")?.call_method0("raise_open_files")?;
    py.import("mapdata")?
        .call_method1("start_pruner", (args.getattr("cache")?,))?;
    let context = cx
        .getattr("multiprocessing")?
        .call_method1("get_context", ("spawn",))?;
    let workers = args.getattr("procs")?;
    let kw = PyDict::new(py);
    kw.set_item("initializer", cx.getattr("_init_worker")?)?;
    kw.set_item("initargs", (args.getattr("cache")?,))?;
    let pool = context.call_method("Pool", (workers,), Some(&kw))?;
    let mut state = Scheduler {
        cx: cx.clone(),
        args: args.clone(),
        pool,
        ns,
        chunk: mp.getattr("CHUNK")?,
        mp,
        pc,
        revisit,
        done: PySet::empty(py)?,
        pending: PyDict::new(py),
        seconds: 0.0.into_bound_py_any(py)?,
        last: 0.0.into_bound_py_any(py)?,
        stored: 0,
        failed: 0,
    };
    cx.getattr("log")?.call_method1(
        "info",
        (
            "helper: %d planning processes, share dir %s",
            args.getattr("procs")?,
            args.getattr("share_dir")?,
        ),
    )?;
    loop {
        let players = spool(cx, args, "players")?;
        let misses = spool(cx, args, "misses")?;
        if let Some([sig, versions]) = expectation(cx, &state.pool, &players)? {
            state.tick(players, misses, sig, versions, plans_code)?;
        }
        cx.getattr("time")?
            .call_method1("sleep", (cx.getattr("POLL_S")?,))?;
    }
}
