//! BeamMP plan intake. Check the relay name and match wanted items
//! before admitting chunks. Only the complete item can reach the cache.
use pyo3::{
    exceptions::{PyException, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
};

type Obj<'py> = Bound<'py, PyAny>;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mp_valid_plans, m)?)?;
    m.add_function(wrap_pyfunction!(mp_on_data, m)?)?;
    m.add_function(wrap_pyfunction!(mp_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(mp_on_item, m)?)?;
    m.add_function(wrap_pyfunction!(mp_keep, m)?)
}

// Exit the context even if a codec, property getter or lock callback failed.
fn scoped<'py, T>(owner: &Obj<'py>, op: impl FnOnce(&Obj<'py>) -> PyResult<T>) -> PyResult<T> {
    let py = owner.py();
    let guard = owner.call_method0("__enter__")?;
    let result = op(&guard);
    match result {
        Ok(item) => {
            owner.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
            Ok(item)
        }
        Err(error) => {
            match owner.call_method1(
                "__exit__",
                (error.get_type(py), error.value(py), error.traceback(py)),
            ) {
                Ok(_) => Err(error),
                Err(exit) => {
                    exit.set_context(py, Some(error));
                    Err(exit)
                }
            }
        }
    }
}

fn readable<'py>(ctx: &Obj<'py>, np: &Bound<'py, PyModule>, data: &Obj<'py>) -> PyResult<bool> {
    let py = ctx.py();
    let load = np.getattr("load")?;
    let input = ctx.getattr("io")?.call_method1("BytesIO", (data,))?;
    let opts = PyDict::new(py);
    opts.set_item("allow_pickle", false)?;
    let archive = load.call((input,), Some(&opts))?;
    scoped(&archive, |file| {
        if !file.getattr("files")?.contains("meta")? || file.getattr("files")?.len()? > 64 {
            return Ok(false);
        }
        // Each member must be readable with object loading disabled.
        for name in file.getattr("files")?.try_iter()? {
            if file
                .get_item(name?)?
                .getattr("dtype")?
                .getattr("hasobject")?
                .is_truthy()?
            {
                return Ok(false);
            }
        }
        let decode = ctx.getattr("json")?.getattr("loads")?;
        let raw = py.get_type::<PyBytes>().call1((file.get_item("meta")?,))?;
        let meta = decode.call1((raw.call_method1("decode", ("utf-8",))?,))?;
        Ok(meta.is_instance_of::<PyDict>()
            && meta
                .call_method1("get", ("plans",))?
                .is_instance_of::<PyList>())
    })
}

#[pyfunction]
fn mp_valid_plans<'py>(ctx: &Obj<'py>, data: &Obj<'py>) -> PyResult<bool> {
    if !data.is_instance_of::<PyBytes>() && !data.is_instance_of::<PyByteArray>() {
        return Ok(false);
    }
    let len = data.len()?;
    if len == 0 || ctx.getattr("ITEM_MAX")?.lt(len)? {
        return Ok(false);
    }
    let py = ctx.py();
    let numpy = py.import("numpy")?;
    match readable(ctx, &numpy, data) {
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(false),
        outcome => outcome,
    }
}

fn count(hub: &Obj<'_>, name: &str, amount: usize) -> PyResult<()> {
    let py = hub.py();
    let stats = hub.getattr(intern!(py, "stats"))?;
    let name = match name {
        "missed" => intern!(py, "missed"),
        "unasked" => intern!(py, "unasked"),
        "dropped" => intern!(py, "dropped"),
        _ => return stats.set_item(name, stats.get_item(name)?.add(amount)?),
    };
    stats.set_item(name, stats.get_item(name)?.add(amount)?)
}

fn unmark<'py>(ctx: &Obj<'py>, hub: &Obj<'py>, pc: &Obj<'py>, cell: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    ctx.call_method1(
        intern!(py, "_mark"),
        (
            hub.getattr(intern!(py, "cache_dir"))?,
            pc.getattr(intern!(py, "signature"))?,
            cell,
            false,
        ),
    )?;
    Ok(())
}

// Relay frames decoded by json.loads use plain dictionaries. Retain get()
// for callback-based mappings and subclasses.
fn field<'py>(msg: &Obj<'py>, name: &Bound<'py, PyString>) -> PyResult<Obj<'py>> {
    if let Ok(dict) = msg.cast_exact::<PyDict>() {
        return Ok(dict
            .get_item(name)?
            .unwrap_or_else(|| msg.py().None().into_bound(msg.py())));
    }
    msg.call_method1("get", (name,))
}

#[pyfunction]
fn mp_on_data<'py>(ctx: &Obj<'py>, hub: &Obj<'py>, data: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    if !data.is_instance_of::<PyString>()
        || !data.contains(intern!(py, "|"))?
        || ctx.getattr(intern!(py, "CHUNK"))?.mul(4)?.lt(data.len()?)?
    {
        return count(hub, "dropped", 1);
    }
    let split = data.call_method1(intern!(py, "partition"), (intern!(py, "|"),))?;
    let msg = match ctx
        .getattr(intern!(py, "json"))?
        .call_method1(intern!(py, "loads"), (split.get_item(2)?,))
    {
        Err(e) if e.is_instance_of::<PyValueError>(py) => return count(hub, "dropped", 1),
        item => item?,
    };
    if !msg.is_instance_of::<PyDict>() || split.get_item(0)?.ne(intern!(py, "S"))? {
        return Ok(());
    }
    let kind = intern!(py, "t");
    if field(&msg, kind)?.eq(intern!(py, "c"))? {
        hub.call_method1(intern!(py, "_chunk"), (msg,))?;
    } else if field(&msg, kind)?.eq(intern!(py, "m"))? {
        let now = ctx
            .getattr(intern!(py, "time"))?
            .call_method0(intern!(py, "monotonic"))?;
        let ids = field(&msg, intern!(py, "items"))?;
        if !ids.is_truthy()? {
            return Ok(());
        }
        for iid in ids.try_iter()? {
            let iid = iid?;
            if !iid.is_instance_of::<PyString>() {
                continue;
            }
            let wanted = hub
                .getattr(intern!(py, "wanted"))?
                .call_method1(intern!(py, "pop"), (iid, py.None()))?;
            if !wanted.is_none() {
                let cell = wanted.get_item(1)?;
                hub.getattr(intern!(py, "missed"))?.set_item(&cell, &now)?;
                count(hub, "missed", 1)?;
                let pc = hub.call_method0(intern!(py, "store"))?;
                if !pc.is_none() {
                    unmark(ctx, hub, &pc, &cell)?;
                }
            }
        }
    }
    Ok(())
}

struct Piece<'py> {
    index: Obj<'py>,
    count: Obj<'py>,
    data: Obj<'py>,
}

impl<'py> Piece<'py> {
    fn decode(ctx: &Obj<'py>, msg: &Obj<'py>) -> PyResult<Self> {
        let int = ctx.py().get_type::<PyInt>();
        let index = int.call1((msg.call_method1("get", ("i",))?,))?;
        let count = int.call1((msg.call_method1("get", ("n",))?,))?;
        let encoded = msg.call_method1("get", ("d",))?;
        let data = if encoded.is_truthy()? {
            ctx.call_method1("b64d", (encoded,))?
        } else {
            ctx.call_method1("b64d", ("",))?
        };
        Ok(Self { index, count, data })
    }

    fn fits(&self, ctx: &Obj<'py>) -> PyResult<bool> {
        // Keep arbitrary precision for wire integers until the cap checks.
        if self.index.lt(0)? || self.index.ge(&self.count)? {
            return Ok(false);
        }
        let chunk = ctx.getattr("CHUNK")?;
        Ok(!self
            .count
            .mul(&chunk)?
            .gt(ctx.getattr("ITEM_MAX")?.add(&chunk)?)?
            && !chunk.lt(self.data.len()?)?)
    }

    // Retain only complete assemblies on the caller's side of the lock.
    fn accept(
        &self,
        ctx: &Obj<'py>,
        hub: &Obj<'py>,
        msg: &Obj<'py>,
        iid: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = ctx.py();
        let now = ctx.getattr("time")?.call_method0("monotonic")?;
        let id = msg.call_method1("get", ("id",))?.str()?;
        scoped(&hub.getattr("lock")?, |_| {
            let parts = hub.getattr("parts")?;
            let mut stale = Vec::new();
            for item in parts.call_method0("items")?.try_iter()? {
                let (k, v): (Obj<'_>, Obj<'_>) = item?.extract()?;
                if now.sub(v.get_item("at")?)?.gt(ctx.getattr("ASSEMBLE_S")?)? {
                    stale.push(k);
                }
            }
            for k in stale {
                parts.call_method1("pop", (k, py.None()))?;
            }
            let compressed = msg.call_method1("get", ("z",))?.eq(1)?;
            // Avoid constructing two dictionaries for every continuation.
            // Subclasses keep their setdefault behavior.
            let previous = if let Ok(map) = parts.cast_exact::<PyDict>() {
                map.get_item(&id)?
            } else {
                None
            };
            let state = if let Some(state) = previous {
                state
            } else {
                let state = PyDict::new(py);
                state.set_item("n", &self.count)?;
                state.set_item("at", &now)?;
                state.set_item("chunks", PyDict::new(py))?;
                state.set_item("iid", iid)?;
                state.set_item("z", compressed)?;
                parts.call_method1("setdefault", (&id, state))?
            };
            if state.get_item("n")?.ne(&self.count)? || state.get_item("iid")?.ne(iid)? {
                return Ok(None);
            }
            let chunks = state.get_item("chunks")?;
            chunks.set_item(&self.index, &self.data)?;
            if self.count.gt(chunks.len()?)? {
                return Ok(None);
            }
            parts.call_method1("pop", (&id, py.None()))?;
            Ok(Some(state))
        })
    }
}

#[pyfunction]
fn mp_chunk<'py>(ctx: &Obj<'py>, hub: &Obj<'py>, msg: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    let iid = field(msg, intern!(py, "iid"))?;
    if !iid.is_instance_of::<PyString>() || !hub.getattr(intern!(py, "wanted"))?.contains(&iid)? {
        return count(hub, "unasked", 1);
    }
    let piece = match Piece::decode(ctx, msg) {
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            return count(hub, "dropped", 1)
        }
        piece => piece?,
    };
    if !piece.fits(ctx)? {
        return count(hub, "dropped", 1);
    }
    let Some(state) = piece.accept(ctx, hub, msg, &iid)? else {
        return Ok(());
    };
    // Allocate references to the chunks only. Python's bytes.join can copy
    // them into the final buffer directly, outside the assembly lock.
    let chunks = state.get_item("chunks")?;
    let total = piece.count.extract::<usize>()?;
    let first = chunks.get_item(0)?;
    let mut data = if total == 1 && first.is_exact_instance_of::<PyBytes>() {
        first
    } else {
        let ordered = PyList::empty(py);
        ordered.append(first)?;
        for j in 1..total {
            ordered.append(chunks.get_item(j)?)?;
        }
        PyBytes::new(py, b"").call_method1(intern!(py, "join"), (ordered,))?
    };
    if state.get_item("z")?.is_truthy()? {
        data = match ctx.call_method1(intern!(py, "_inflate"), (&data,)) {
            Err(e) if e.is_instance_of::<PyException>(py) => {
                hub.getattr(intern!(py, "wanted"))?
                    .call_method1(intern!(py, "pop"), (&iid, py.None()))?;
                return count(hub, "refused", 1);
            }
            result => result?,
        };
    }
    hub.call_method1(intern!(py, "on_item"), (iid, data))?;
    Ok(())
}

// Native records are triples. Accept other Python iterables from a host
// callback with the same unpacking errors as the public Hub object.
fn request<'py>(item: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(tuple) = item.cast_exact::<PyTuple>() {
        if tuple.len() == 3 {
            return Ok((tuple.get_item(0)?, tuple.get_item(1)?));
        }
    }
    let mut entries = match item.try_iter() {
        Err(e)
            if e.is_instance_of::<PyTypeError>(item.py())
                && !item.get_type().hasattr("__iter__")?
                && !item.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                item.get_type().name()?
            )))
        }
        result => result?,
    };
    let mut take = |i: usize| {
        entries.next().unwrap_or_else(|| {
            Err(PyValueError::new_err(format!(
                "not enough values to unpack (expected 3, got {i})"
            )))
        })
    };
    let key = take(0)?;
    let cell = take(1)?;
    let _when = take(2)?;
    if entries.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        ));
    }
    Ok((key, cell))
}

#[pyfunction]
fn mp_on_item<'py>(
    ctx: &Obj<'py>,
    hub: &Obj<'py>,
    iid: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<()> {
    let py = hub.py();
    let item = hub
        .getattr("wanted")?
        .call_method1("pop", (iid, (py.None(), py.None(), py.None())))?;
    let (key, cell) = request(&item)?;
    let pc = hub.call_method0("store")?;
    if key.is_none() || pc.is_none() {
        return Ok(());
    }
    let result = hub.call_method1("_keep", (&pc, key, &cell, data));
    match unmark(ctx, hub, &pc, &cell) {
        Ok(()) => result.map(|_| ()),
        Err(cleanup) => {
            if let Err(previous) = result {
                cleanup.set_context(py, Some(previous));
            }
            Err(cleanup)
        }
    }
}

fn refuse<'py>(ctx: &Obj<'py>, hub: &Obj<'py>, key: &Obj<'py>, reason: &str) -> PyResult<()> {
    count(hub, "refused", 1)?;
    ctx.getattr("log")?.call_method1("info", (reason, key))?;
    Ok(())
}

#[pyfunction]
fn mp_keep<'py>(
    ctx: &Obj<'py>,
    hub: &Obj<'py>,
    pc: &Obj<'py>,
    key: &Obj<'py>,
    cell: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<()> {
    let py = ctx.py();
    let matched = ctx.getattr("_KEY")?.call_method1("fullmatch", (key,))?;
    if matched.is_truthy()? && ctx.call_method1("local_only", (cell,))?.is_truthy()? {
        return refuse(
            ctx,
            hub,
            key,
            "share: plans of %s refused (made here with data that stays on this computer)",
        );
    }
    if !matched.is_truthy()?
        || matched
            .call_method1("group", (1,))?
            .ne(pc.getattr("signature")?)?
        || !ctx.call_method1("valid_plans", (data,))?.is_truthy()?
    {
        return refuse(
            ctx,
            hub,
            key,
            "share: plans of %s refused (not readable plans)",
        );
    }
    let revisit = py.import("revisit")?;
    let cache = py.import("plancache")?;
    let store = revisit.getattr("store")?;
    let root = pc.getattr("persist")?.get_item(0)?;
    let storage_key = pc.call_method1("_revisit_key", (cell,))?;
    let files = PyDict::new(py);
    files.set_item("plans.npz", data)?;
    let options = PyDict::new(py);
    options.set_item("where", pc.call_method1("_where", (cell,))?)?;
    let marker = revisit
        .getattr("format_marker")?
        .call1(("plans", cache.call_method0("plans_format")?))?;
    options.set_item("code", marker)?;
    let stored = store.call((root, "plans", storage_key, files), Some(&options))?;
    count(
        hub,
        if stored.is_truthy()? {
            "kept"
        } else {
            "not_kept"
        },
        1,
    )?;
    count(hub, "bytes_in", data.len()?)
}
