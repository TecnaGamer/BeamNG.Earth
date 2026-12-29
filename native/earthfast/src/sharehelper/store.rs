//! The BeamMP helper's spool and atomic plan publication. Keep the host's
//! compression, JSON and file protocols until the helper owns those services.
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    intern,
    prelude::*,
    types::*,
};

type Obj<'py> = Bound<'py, PyAny>;

fn open_file<'py>(
    cx: &Bound<'py, PyModule>,
    name: &Obj<'py>,
    write: bool,
    body: impl FnOnce(&Obj<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let open = match cx.dict().get_item(intern!(py, "open"))? {
        Some(f) => f,
        None => py.import("builtins")?.getattr(intern!(py, "open"))?,
    };
    let opts = PyDict::new(py);
    opts.set_item("encoding", if write { "ascii" } else { "utf-8" })?;
    let owner = if write {
        open.call((name, "w"), Some(&opts))?
    } else {
        open.call((name,), Some(&opts))?
    };
    let exit = owner.getattr(intern!(py, "__exit__"))?;
    let stream = owner.call_method0(intern!(py, "__enter__"))?;
    match body(&stream) {
        Ok(value) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(Some(value))
        }
        Err(err) => {
            if cx
                .call_method1("_sh_exit_error", (exit, err.value(py)))?
                .is_truthy()?
            {
                Ok(None)
            } else {
                Err(err)
            }
        }
    }
}

#[pyfunction]
pub(super) fn sh_read<'py>(
    cx: &Bound<'py, PyModule>,
    path: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    match open_file(cx, path, false, |file| {
        cx.getattr(intern!(py, "json"))?
            .call_method1(intern!(py, "load"), (file,))
    }) {
        Err(err)
            if err.is_instance_of::<PyOSError>(py) || err.is_instance_of::<PyValueError>(py) =>
        {
            Ok(None)
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn sh_store_put<'py>(
    cx: &Bound<'py, PyModule>,
    share_dir: &Obj<'py>,
    iid: &Obj<'py>,
    key: &Obj<'py>,
    code: &Obj<'py>,
    data: &Obj<'py>,
    chunk: &Obj<'py>,
) -> PyResult<()> {
    let py = cx.py();
    let z = cx
        .getattr(intern!(py, "zlib"))?
        .call_method1(intern!(py, "compress"), (data, 6))?;
    // Preserve the supplied chunk's index and addition protocols, including
    // unusual step sizes. Production uses one 24 KiB slice per plugin frame.
    let parts = PyList::empty(py);
    let steps = py
        .get_type::<PyRange>()
        .call1((0, z.len()?.max(1), chunk))?;
    let slice = py.get_type::<PySlice>();
    for index in steps.try_iter()? {
        let start = index?;
        let b64 = cx.getattr(intern!(py, "b64"))?;
        let stop = start.add(chunk)?;
        let part = z.get_item(slice.call1((start, stop))?)?;
        parts.append(b64.call1((part,))?)?;
    }
    let fields = PyDict::new(py);
    fields.set_item("iid", iid)?;
    fields.set_item("key", key)?;
    fields.set_item("c", code)?;
    fields.set_item("n", parts.len())?;
    fields.set_item("z", 1)?;
    let opts = PyDict::new(py);
    opts.set_item("separators", (",", ":"))?;
    let head = cx.getattr(intern!(py, "json"))?.call_method(
        intern!(py, "dumps"),
        (fields,),
        Some(&opts),
    )?;
    let os = || cx.getattr(intern!(py, "os"));
    let join = || {
        os()?
            .getattr(intern!(py, "path"))?
            .getattr(intern!(py, "join"))
    };
    let dir = join()?.call1((share_dir, "store", iid.get_item(slice.call1((2,))?)?))?;
    let opts = PyDict::new(py);
    opts.set_item("exist_ok", true)?;
    os()?.call_method(intern!(py, "makedirs"), (&dir,), Some(&opts))?;
    let tmp = join()?.call1((&dir, iid.add(".helper.tmp")?))?;
    open_file(cx, &tmp, true, |file| {
        let write = file.getattr(intern!(py, "write"))?;
        let sep = intern!(py, "\n");
        let body = head
            .add(sep)?
            .add(sep.call_method1(intern!(py, "join"), (&parts,))?)?;
        write.call1((body,))
    })?;
    os()?
        .getattr(intern!(py, "replace"))?
        .call1((tmp, join()?.call1((dir, iid))?))?;
    Ok(())
}
