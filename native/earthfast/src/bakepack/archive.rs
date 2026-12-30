//! Baked regional plan archives. Preserve the host file and JSON protocols,
//! keeping the index resident and reading a requested item only on demand.
use pyo3::{
    exceptions::{PyUnboundLocalError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyList},
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn open<'py>(cx: &Ctx<'py>, path: &Obj<'py>, mode: &str) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let opener = match cx.dict().get_item(intern!(py, "open"))? {
        Some(f) => f,
        None => py
            .import(intern!(py, "builtins"))?
            .getattr(intern!(py, "open"))?,
    };
    opener.call1((path, mode))
}

// A failing nested body can still be suppressed by either context manager.
// The small host adapter lets __exit__ observe Python's active exception.
fn scoped<'py>(
    cx: &Ctx<'py>,
    owner: Obj<'py>,
    body: impl FnOnce(&Obj<'py>) -> PyResult<()>,
) -> PyResult<()> {
    let py = cx.py();
    let exit = owner.getattr(intern!(py, "__exit__"))?;
    let file = owner.call_method0(intern!(py, "__enter__"))?;
    match body(&file) {
        Ok(()) => {
            exit.call1((py.None(), py.None(), py.None()))?;
        }
        Err(e) => {
            if !cx
                .call_method1(intern!(py, "_bp_exit_error"), (exit, e.value(py)))?
                .is_truthy()?
            {
                return Err(e);
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bp_writer_init<'py>(cx: &Ctx<'py>, this: &Obj<'py>, path: &Obj<'py>) -> PyResult<()> {
    let py = cx.py();
    this.setattr(intern!(py, "path"), path)?;
    this.setattr(intern!(py, "tmp"), path.add(".tmp")?)?;
    let name = this.getattr(intern!(py, "tmp"))?.add(".body")?;
    this.setattr(intern!(py, "body"), open(cx, &name, "wb")?)?;
    this.setattr(intern!(py, "items"), PyDict::new(py))?;
    this.setattr(intern!(py, "off"), 0)?;
    Ok(())
}

#[pyfunction]
pub(super) fn bp_writer_add<'py>(
    cx: &Ctx<'py>,
    this: &Obj<'py>,
    key: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<()> {
    let py = cx.py();
    let items = intern!(py, "items");
    if this.getattr(items)?.contains(key)? {
        return Ok(());
    }
    this.getattr(intern!(py, "body"))?
        .call_method1(intern!(py, "write"), (data,))?;
    let off = intern!(py, "off");
    let pos = PyList::empty(py);
    pos.append(this.getattr(off)?)?;
    pos.append(data.len()?)?;
    this.getattr(items)?.set_item(key, pos)?;
    this.setattr(off, this.getattr(off)?.add(data.len()?)?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn bp_writer_close<'py>(
    cx: &Ctx<'py>,
    this: &Obj<'py>,
    meta: &Obj<'py>,
) -> PyResult<usize> {
    let py = cx.py();
    this.getattr(intern!(py, "body"))?
        .call_method0(intern!(py, "close"))?;
    let items = intern!(py, "items");
    let doc = PyDict::new(py);
    doc.set_item(intern!(py, "meta"), meta)?;
    doc.set_item(items, this.getattr(items)?)?;
    let options = PyDict::new(py);
    options.set_item(intern!(py, "sort_keys"), true)?;
    let index = cx
        .getattr(intern!(py, "json"))?
        .call_method(intern!(py, "dumps"), (doc,), Some(&options))?
        .call_method1(intern!(py, "encode"), ("utf-8",))?;
    let tmp = || this.getattr(intern!(py, "tmp"));
    scoped(cx, open(cx, &tmp()?, "wb")?, |out| {
        scoped(cx, open(cx, &tmp()?.add(".body")?, "rb")?, |body| {
            let write = intern!(py, "write");
            let magic = cx.getattr(intern!(py, "MAGIC"))?;
            let len = cx
                .getattr(intern!(py, "struct"))?
                .call_method1(intern!(py, "pack"), ("<Q", index.len()?))?;
            out.call_method1(write, (magic.add(len)?.add(index)?,))?;
            loop {
                let chunk = body.call_method1(intern!(py, "read"), (1 << 20,))?;
                if !chunk.is_truthy()? {
                    break;
                }
                out.call_method1(write, (chunk,))?;
            }
            Ok(())
        })
    })?;
    let os = || cx.getattr(intern!(py, "os"));
    os()?.call_method1(intern!(py, "remove"), (tmp()?.add(".body")?,))?;
    os()?.call_method1(
        intern!(py, "replace"),
        (tmp()?, this.getattr(intern!(py, "path"))?),
    )?;
    this.getattr(items)?.len()
}

fn unbound(name: &str) -> PyErr {
    PyUnboundLocalError::new_err(format!(
        "cannot access local variable '{name}' where it is not associated with a value"
    ))
}

#[pyfunction]
pub(super) fn bp_pack_init<'py>(cx: &Ctx<'py>, this: &Obj<'py>, path: &Obj<'py>) -> PyResult<()> {
    let py = cx.py();
    this.setattr(intern!(py, "path"), path)?;
    let magic = || cx.getattr(intern!(py, "MAGIC"));
    let mut size = None;
    let mut index = None;
    scoped(cx, open(cx, path, "rb")?, |file| {
        let read = intern!(py, "read");
        if file.call_method1(read, (magic()?.len()?,))?.ne(magic()?)? {
            let name = path.call_method1(intern!(py, "__format__"), ("",))?;
            return Err(PyValueError::new_err(
                name.add(": not a bake pack")?.unbind(),
            ));
        }
        let n = cx
            .getattr(intern!(py, "struct"))?
            .call_method1(
                intern!(py, "unpack"),
                ("<Q", file.call_method1(read, (8,))?),
            )?
            .get_item(0)?;
        size = Some(n.clone());
        let loads = cx
            .getattr(intern!(py, "json"))?
            .getattr(intern!(py, "loads"))?;
        let text = file
            .call_method1(read, (n,))?
            .call_method1(intern!(py, "decode"), ("utf-8",))?;
        index = Some(loads.call1((text,))?);
        Ok(())
    })?;
    let start = (magic()?.len()? + 8)
        .into_pyobject(py)?
        .add(size.ok_or_else(|| unbound("n"))?)?;
    this.setattr(intern!(py, "base"), start)?;
    let index = index.ok_or_else(|| unbound("index"))?;
    for key in [intern!(py, "meta"), intern!(py, "items")] {
        let value = index.call_method1(intern!(py, "get"), (key,))?;
        this.setattr(
            key,
            if value.is_truthy()? {
                value
            } else {
                PyDict::new(py).into_any()
            },
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bp_pack_get<'py>(
    cx: &Ctx<'py>,
    this: &Obj<'py>,
    key: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = cx.py();
    let at = this
        .getattr(intern!(py, "items"))?
        .call_method1(intern!(py, "get"), (key,))?;
    if at.is_none() {
        return Ok(None);
    }
    let mut data = None;
    scoped(
        cx,
        open(cx, &this.getattr(intern!(py, "path"))?, "rb")?,
        |file| {
            let offset = this.getattr(intern!(py, "base"))?.add(at.get_item(0)?)?;
            file.call_method1(intern!(py, "seek"), (offset,))?;
            data = Some(file.call_method1(intern!(py, "read"), (at.get_item(1)?,))?);
            Ok(())
        },
    )?;
    let data = data.ok_or_else(|| unbound("data"))?;
    Ok(data
        .len()?
        .into_pyobject(py)?
        .as_any()
        .eq(at.get_item(1)?)?
        .then_some(data))
}

#[pyfunction]
pub(super) fn bp_index_of<'py>(cx: &Ctx<'py>, folder: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let os = || cx.getattr(intern!(py, "os"));
    let path = || os()?.getattr(intern!(py, "path"));
    let join = |name: &Obj<'py>| path()?.call_method1(intern!(py, "join"), (folder, name));
    let names = os()?.call_method1(intern!(py, "listdir"), (folder,))?;
    let sorted = py
        .import(intern!(py, "builtins"))?
        .call_method1(intern!(py, "sorted"), (names,))?;
    let out = PyList::empty(py);
    let bbox = intern!(py, "bbox");
    let meta = intern!(py, "meta");
    let items = intern!(py, "items");
    for entry in sorted.try_iter()? {
        let name = entry?;
        if !name
            .call_method1(
                intern!(py, "endswith"),
                (cx.getattr(intern!(py, "SUFFIX"))?,),
            )?
            .is_truthy()?
        {
            continue;
        }
        let pack = cx.getattr(intern!(py, "Pack"))?.call1((join(&name)?,))?;
        let row = PyDict::new(py);
        row.set_item(intern!(py, "name"), &name)?;
        row.set_item(
            intern!(py, "size"),
            path()?.call_method1(intern!(py, "getsize"), (join(&name)?,))?,
        )?;
        row.set_item(
            bbox,
            pack.getattr(meta)?
                .call_method1(intern!(py, "get"), (bbox,))?,
        )?;
        let fields = PyDict::new(py);
        for pair in pack.getattr(meta)?.call_method0(items)?.try_iter()? {
            let pair = pair?;
            let k = pair.get_item(0)?;
            if !k.eq(bbox)? && !k.eq(intern!(py, "made"))? {
                fields.set_item(k, pair.get_item(1)?)?;
            }
        }
        row.set_item(meta, fields)?;
        row.set_item(items, pack.getattr(items)?.len()?)?;
        out.append(row)?;
    }
    let doc = PyDict::new(py);
    doc.set_item(intern!(py, "packs"), out)?;
    Ok(doc)
}
