//! The BeamMP helper's spool and atomic plan publication. Keep the host's
//! compression, JSON and file protocols until the helper owns those services.
use pyo3::{
    exceptions::{PyOSError, PyValueError},
    intern,
    prelude::*,
    types::*,
};

type Obj<'py> = Bound<'py, PyAny>;

// The launcher treats "Zp" as a control message. Encode index 25 directly
// with the plugin's dash, avoiding a separate replacement scan and copy.
fn encode(data: &[u8]) -> Vec<u8> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXY-abcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::with_capacity(data.len().div_ceil(3) * 4);
    let mut blocks = data.chunks_exact(3);
    for b in &mut blocks {
        out.extend_from_slice(&[
            TABLE[(b[0] >> 2) as usize],
            TABLE[(((b[0] & 3) << 4) | (b[1] >> 4)) as usize],
            TABLE[(((b[1] & 15) << 2) | (b[2] >> 6)) as usize],
            TABLE[(b[2] & 63) as usize],
        ]);
    }
    match blocks.remainder() {
        [x] => out.extend_from_slice(&[
            TABLE[(x >> 2) as usize],
            TABLE[((x & 3) << 4) as usize],
            b'=',
            b'=',
        ]),
        [x, y] => out.extend_from_slice(&[
            TABLE[(x >> 2) as usize],
            TABLE[(((x & 3) << 4) | (y >> 4)) as usize],
            TABLE[((y & 15) << 2) as usize],
            b'=',
        ]),
        _ => {}
    }
    out
}

#[pyfunction]
pub(super) fn sh_b64<'py>(cx: &Bound<'py, PyModule>, data: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    // CPython's simple contiguous buffer request preserves the errors of
    // non-byte inputs. Actual compressed frames are already immutable bytes.
    let owned;
    let bytes = if let Ok(raw) = data.cast::<PyBytes>() {
        raw
    } else {
        let copy = py.import("io")?.call_method0("BytesIO")?;
        copy.call_method1("write", (data,))?;
        owned = copy.call_method0("getvalue")?;
        owned.cast::<PyBytes>()?
    };
    Ok(PyString::from_bytes(py, &encode(bytes.as_bytes()))?.into_any())
}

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
