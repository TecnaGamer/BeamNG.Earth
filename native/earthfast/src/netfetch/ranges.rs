//! RemoteFile bridge. Keep Python's Fetcher, file I/O, lock context managers
//! and executor. Never wait for an event while holding a process lock.
mod core;
use pyo3::exceptions::{PyOverflowError, PyZeroDivisionError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyMemoryView, PySlice};

type Obj<'py> = Bound<'py, PyAny>;
type Blocks<'py> = Bound<'py, PyDict>;

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RANGE_READER_ABI", 2)?;
    m.add_class::<RangeMemory>()?;
    m.add_function(wrap_pyfunction!(range_read, m)?)?;
    m.add_function(wrap_pyfunction!(range_request, m)?)?;
    m.add_function(wrap_pyfunction!(range_store, m)?)?;
    m.add_function(wrap_pyfunction!(range_cached, m)?)?;
    m.add_function(wrap_pyfunction!(range_claim, m)?)?;
    m.add_function(wrap_pyfunction!(range_runs, m)?)?;
    m.add_function(wrap_pyfunction!(range_wait, m)?)?;
    m.add_function(wrap_pyfunction!(range_retry_delay, m)?)?;
    Ok(())
}

// A mapped file is held by a Python reference, like immutable response bytes.
// Only mapped blocks expire on the worker's periodic sweep. Eviction drops
// our reference without closing the file under any outstanding read.
struct Resident {
    data: Py<PyAny>,
    mapped_at: Option<f64>,
}

#[pyclass]
struct RangeMemory(core::Cache<Resident>);

#[pymethods]
impl RangeMemory {
    #[new]
    fn new() -> Self {
        Self(core::Cache::new())
    }

    fn get(&mut self, path: &[u8], i: usize, clock: &Obj<'_>) -> PyResult<Option<Py<PyAny>>> {
        let Some(entry) = self.0.get_mut(path, i) else {
            return Ok(None);
        };
        if entry.mapped_at.is_some() {
            entry.mapped_at = Some(clock.call0()?.extract()?);
        }
        Ok(Some(entry.data.clone_ref(clock.py())))
    }

    fn put(
        &mut self,
        path: &[u8],
        i: usize,
        block: &Obj<'_>,
        limit: isize,
        clock: &Obj<'_>,
    ) -> PyResult<()> {
        let mapped_at = if block.is_instance_of::<PyBytes>() {
            None
        } else {
            Some(clock.call0()?.extract()?)
        };
        let item = Resident {
            data: block.clone().unbind(),
            mapped_at,
        };
        self.0
            .put(path, i, item, block.len()?, limit.max(0) as usize);
        Ok(())
    }

    fn drop_idle(&mut self, now: f64, keep: f64) -> usize {
        let cutoff = now - keep;
        self.0
            .remove_if(|item| item.mapped_at.is_some_and(|at| at <= cutoff))
    }

    fn mapped(&self) -> (usize, usize) {
        self.0
            .entries()
            .filter(|(_, _, item, _)| item.mapped_at.is_some())
            .fold((0, 0), |(n, total), (_, _, _, bytes)| {
                (n + 1, total + bytes)
            })
    }

    // Snapshot in LRU order. Decode cache paths with the platform filesystem codec.
    fn items<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let decode = py.import("os")?.getattr("fsdecode")?;
        let out = PyList::empty(py);
        for (path, i, item, _) in self.0.entries() {
            let key = (decode.call1((PyBytes::new(py, path),))?, i);
            out.append((key, item.data.bind(py)))?;
        }
        Ok(out)
    }

    #[getter]
    fn used(&self) -> usize {
        self.0.used
    }

    fn clear(&mut self) {
        self.0 = core::Cache::new();
    }
}

#[pyfunction]
fn range_retry_delay<'py>(ttl: &Obj<'py>, retry: &Obj<'py>, failures: u32) -> PyResult<Obj<'py>> {
    // Keep integer delays as integers and preserve the caller's TTL on ties.
    let delay = retry.mul(core::retry_multiplier(failures))?;
    Ok(if delay.lt(ttl)? { delay } else { ttl.clone() })
}

fn error(module: &Obj<'_>, name: &str, message: String) -> PyResult<PyErr> {
    Ok(PyErr::from_value(module.call_method1(name, (message,))?))
}

fn positive(n: usize) -> PyResult<usize> {
    if n == 0 {
        Err(PyZeroDivisionError::new_err(
            "integer division or modulo by zero",
        ))
    } else {
        Ok(n)
    }
}

#[pyfunction]
fn range_read<'py>(
    module: &Obj<'py>,
    reader: &Obj<'py>,
    start: usize,
    end: usize,
    kind: &Obj<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = reader.py();
    let block = positive(reader.getattr(intern!(reader.py(), "block"))?.extract()?)?;
    let size = || {
        reader
            .getattr(intern!(reader.py(), "size"))?
            .extract::<Option<usize>>()
    };
    let Some(w) = core::window(start, end, size()?, block) else {
        return Ok(PyBytes::new(py, b""));
    };
    let got = reader
        .call_method1(intern!(py, "blocks"), (w.first, w.last, kind))?
        .cast_into::<PyDict>()?;
    // An initially unknown size may have been learned while fetching.
    let Some(w) = core::window(start, start + w.count, size()?, block) else {
        return Ok(PyBytes::new(py, b""));
    };
    let last_byte = start + w.count - 1;
    if w.last - w.first == 1 {
        if let Some(one) = got.get_item(w.first)? {
            if let Ok(bytes) = one.cast::<PyBytes>() {
                let data = bytes.as_bytes();
                if w.skip == 0 && w.count == data.len() {
                    return Ok(bytes.clone());
                }
                if let Some(slice) = data.get(w.skip..w.skip + w.count) {
                    return Ok(PyBytes::new(py, slice));
                }
            }
        }
    }
    let mut parts = Vec::with_capacity(got.len());
    let mut missing = Vec::new();
    for i in w.first..w.last {
        match got.get_item(i)? {
            Some(part) => parts.push(part),
            None => missing.push(i),
        }
    }
    if !missing.is_empty() {
        return Err(error(
            module,
            "RangeError",
            format!("missing blocks {missing:?} for range {start}-{last_byte}"),
        )?);
    }

    // Clip each block at its own file offset. A short interior block must
    // report a short read, even if the final block has more data available.
    let bounds = |i: usize| {
        let offset = (w.first + i) * block;
        (start.saturating_sub(offset), start + w.count - offset)
    };
    let result = if parts.iter().all(|p| p.is_instance_of::<PyBytes>()) {
        let mut slices = Vec::with_capacity(parts.len());
        for (i, part) in parts.iter().enumerate() {
            let data = part.cast::<PyBytes>()?.as_bytes();
            let (a, b) = bounds(i);
            slices.push(&data[a.min(data.len())..b.min(data.len())]);
        }
        let total = slices.iter().map(|s| s.len()).sum::<usize>();
        PyBytes::new_with(py, total, |out| {
            if total >= 1 << 20 {
                py.detach(|| core::assemble(&slices, 0, out));
            } else {
                core::assemble(&slices, 0, out);
            }
            Ok(())
        })?
    } else {
        // A view keeps its mapping alive and touches only the requested
        // pages. Do not borrow a raw pointer across a GIL release.
        let views = PyList::empty(py);
        for (i, part) in parts.iter().enumerate() {
            let (a, b) = bounds(i);
            let view = PyMemoryView::from(part)?;
            let end = b.min(view.len()?);
            views.append(view.get_item(PySlice::new(
                py,
                a.min(end) as isize,
                end as isize,
                1,
            ))?)?;
        }
        PyBytes::new(py, b"")
            .call_method1("join", (views,))?
            .cast_into::<PyBytes>()?
    };
    let available = result.as_bytes().len();
    if available != w.count {
        return Err(error(
            module,
            "RangeError",
            format!("short read for range {start}-{last_byte}: {available} bytes"),
        )?);
    }
    Ok(result)
}

fn content_range(module: &Obj<'_>, headers: &Obj<'_>) -> PyResult<Option<core::ContentRange>> {
    let raw = headers
        .call_method1("get", ("content-range", ""))?
        .call_method0("strip")?;
    let m = module
        .getattr("CONTENT_RANGE")?
        .call_method1("fullmatch", (raw,))?;
    if m.is_none() {
        return Ok(None);
    }
    let int = module.py().get_type::<PyInt>();
    let num = |i: usize| int.call1((m.get_item(i)?,))?.extract::<usize>();
    let total = if m.get_item(3)?.eq("*")? {
        None
    } else {
        Some(num(3)?)
    };
    Ok(Some((num(1)?, num(2)?, total)))
}

fn reply<'py>(
    module: &Obj<'py>,
    reader: &Obj<'py>,
    url: &Obj<'py>,
    r: &Obj<'py>,
    start: usize,
    end: usize,
) -> PyResult<(Bound<'py, PyBytes>, Option<usize>)> {
    let body = r.getattr("body")?.cast_into::<PyBytes>()?;
    let tag = reader.getattr("if_match")?;
    let headers = r.getattr("headers")?;
    if tag.is_truthy()? {
        let etag = headers.call_method1("get", ("etag", &tag))?;
        if !etag.call_method0("strip")?.eq(&tag)? {
            return Err(error(
                module,
                "Changed",
                format!("{url}: {etag} is not {tag}"),
            )?);
        }
    }
    let status = r.getattr("status")?.extract()?;
    let range = if status == 206 {
        content_range(module, &headers)?
    } else {
        None
    };
    let known = reader.getattr(intern!(reader.py(), "size"))?.extract()?;
    let count = body.as_bytes().len();
    use core::Invalid::*;
    match core::validate(start, end, known, status, range, count) {
        Ok(valid) => {
            let trimmed = if valid.count == count {
                body
            } else {
                PyBytes::new(reader.py(), &body.as_bytes()[..valid.count])
            };
            Ok((trimmed, valid.size))
        }
        Err(reason) => {
            let why = match reason {
                ContentRange => format!(
                    "bad Content-Range {}",
                    headers.call_method1("get", ("content-range",))?.repr()?
                ),
                Beyond(n) => format!("Content-Range extends beyond file size {n}"),
                Size(n, expected) => format!("size {n} differs from the index's {expected}"),
                Coverage(a, b) => format!("Content-Range does not cover {a}-{}", b as i128 - 1),
                Status(n) => format!("HTTP {n} without the range"),
                Length(n, a, b) => format!("{n} bytes for range {a}-{}", b as i128 - 1),
            };
            Err(error(module, "RangeError", format!("{url}: {why}"))?)
        }
    }
}

#[pyfunction]
fn range_request<'py>(
    module: &Obj<'py>,
    reader: &Obj<'py>,
    i0: usize,
    i1: usize,
    kind: &Obj<'py>,
    marker: &Obj<'py>,
) -> PyResult<(Bound<'py, PyBytes>, Option<usize>)> {
    let py = reader.py();
    let block = positive(reader.getattr(intern!(reader.py(), "block"))?.extract()?)?;
    let offset = |i: usize| {
        i.checked_mul(block)
            .ok_or_else(|| PyOverflowError::new_err("range offset overflow"))
    };
    let start = offset(i0)?;
    let limit = offset(i1)?;
    let end = reader
        .getattr("size")?
        .extract::<Option<usize>>()?
        .map_or(limit, |n| limit.min(n));
    let fetcher = reader.getattr("fetcher")?;
    let urls = reader.getattr("urls")?;
    let primary = urls.get_item(0)?;
    if fetcher
        .call_method1("miss_alive", (marker, &primary))?
        .is_truthy()?
    {
        return Err(error(
            module,
            "Missing",
            format!("{primary}: not found (remembered)"),
        )?);
    }
    let count = positive(urls.len()?)?;
    let first = core::mirror(i0, positive(module.getattr("MAX_RUN")?.extract()?)?, count);
    let netfetch = module.getattr("netfetch")?;
    for index in 0..count {
        let url = urls.get_item((first + index) % count)?;
        let hd = PyDict::new(py);
        hd.set_item("Range", format!("bytes={start}-{}", end as i128 - 1))?;
        let tag = reader.getattr("if_match")?;
        if tag.is_truthy()? {
            hd.set_item("If-Match", &tag)?;
        }
        let args = PyDict::new(py);
        args.set_item("kind", kind)?;
        args.set_item("headers", hd)?;
        match fetcher.call_method("get", (&url,), Some(&args)) {
            Ok(r) => return reply(module, reader, &url, &r, start, end),
            Err(e) => {
                if tag.is_truthy()?
                    && e.is_instance(py, &netfetch.getattr("FetchFailed")?)
                    && e.value(py).getattr("status")?.eq(412)?
                {
                    let err = error(module, "Changed", format!("{url}: no longer {tag}"))?;
                    err.set_cause(py, Some(e));
                    return Err(err);
                }
                if e.is_instance(py, &netfetch.getattr("NotFound")?) {
                    reader.call_method1("_mark_missing", (marker,))?;
                    let err = error(module, "Missing", format!("{url}: not found"))?;
                    err.set_cause(py, Some(e));
                    return Err(err);
                }
                if index + 1 == count || !e.is_instance(py, &module.getattr("_FAILOVER")?) {
                    return Err(e);
                }
            }
        }
    }
    Err(error(
        module,
        "RangeError",
        format!("no mirror of {primary} could deliver"),
    )?)
}

#[pyfunction]
fn range_store<'py>(
    reader: &Obj<'py>,
    first: usize,
    last: usize,
    body: &Bound<'py, PyBytes>,
) -> PyResult<Blocks<'py>> {
    let block = positive(reader.getattr(intern!(reader.py(), "block"))?.extract()?)?;
    let out = PyDict::new(reader.py());
    for (i, chunk) in (first..last).zip(body.as_bytes().chunks(block)) {
        let bytes = if chunk.len() == body.as_bytes().len() {
            body.clone()
        } else {
            PyBytes::new(reader.py(), chunk)
        };
        reader.call_method1("_store", (i, &bytes))?;
        out.set_item(i, bytes)?;
    }
    Ok(out)
}

fn cached(
    reader: &Obj<'_>,
    out: &Blocks<'_>,
    indices: impl Iterator<Item = usize>,
) -> PyResult<Vec<usize>> {
    let get = reader.getattr(intern!(reader.py(), "_block_from_cache"))?;
    let mut missing = Vec::new();
    for i in indices {
        let bytes = get.call1((i,))?;
        if bytes.is_none() {
            missing.push(i);
        } else {
            out.set_item(i, bytes)?;
        }
    }
    Ok(missing)
}

#[pyfunction]
fn range_cached<'py>(
    reader: &Obj<'py>,
    first: usize,
    mut last: usize,
    kind: &Obj<'py>,
) -> PyResult<(Blocks<'py>, Vec<usize>)> {
    if let Some(size) = reader
        .getattr(intern!(reader.py(), "size"))?
        .extract::<Option<usize>>()?
    {
        let block = positive(reader.getattr(intern!(reader.py(), "block"))?.extract()?)?;
        last = last.min(size.div_ceil(block));
    }
    let out = PyDict::new(reader.py());
    let mut missing = cached(reader, &out, first..last)?;
    if kind.eq("cached_only")? {
        missing.clear();
    }
    Ok((out, missing))
}

type Waiters<'py> = Vec<(usize, Obj<'py>)>;

/// Called with the reader's thread lock held. No disk/network calls here.
#[pyfunction]
fn range_claim<'py>(
    inflight: &Blocks<'py>,
    missing: Vec<usize>,
    event: &Obj<'py>,
) -> PyResult<(Vec<usize>, Waiters<'py>)> {
    let mut mine = Vec::new();
    let mut theirs = Vec::new();
    for i in missing {
        if let Some(ev) = inflight.get_item(i)? {
            theirs.push((i, ev));
        } else {
            if let Err(e) = event.call0().and_then(|ev| inflight.set_item(i, ev)) {
                for key in mine {
                    inflight.del_item(key)?;
                }
                return Err(e);
            }
            mine.push(i);
        }
    }
    Ok((mine, theirs))
}

#[pyfunction]
fn range_runs<'py>(
    module: &Obj<'py>,
    reader: &Obj<'py>,
    mine: Vec<usize>,
    out: &Blocks<'py>,
    kind: &Obj<'py>,
    held: &Bound<'py, PyList>,
) -> PyResult<(Vec<core::Run>, Vec<usize>)> {
    // The previous owner may have finished before we claimed its event.
    let need = cached(reader, out, mine.into_iter())?;
    let take = module.getattr("xproc")?.getattr("take")?;
    let mut later = Vec::new();
    for i in need {
        let path = reader.call_method1("_lock_path", (i,))?;
        if take.call1((path, kind))?.is_truthy()? {
            // The caller releases every recorded lock in finally, even if
            // acquiring a later one throws.
            held.append(i)?;
        } else {
            later.push(i);
        }
    }
    // A competing process might also have filled the cache just before take().
    let pending = cached(reader, out, held.extract::<Vec<usize>>()?.into_iter())?;
    let known = !reader.getattr(intern!(reader.py(), "size"))?.is_none();
    let max = module.getattr("MAX_RUN")?.extract()?;
    let parallel = module.getattr("PAR_BLOCKS")?.extract::<isize>()?.max(0) as usize;
    Ok((core::batches(&pending, known, max, parallel), later))
}

/// Only wait for other owners once our process locks are released. On
/// failure of the original owner, retry the missing block ourselves.
#[pyfunction]
fn range_wait<'py>(
    reader: &Obj<'py>,
    out: &Blocks<'py>,
    kind: &Obj<'py>,
    theirs: Waiters<'py>,
) -> PyResult<()> {
    for (i, event) in theirs {
        event.call_method0("wait")?;
        let mut bytes = reader.call_method1("_block_from_cache", (i,))?;
        if bytes.is_none() {
            bytes = reader
                .call_method1("_fetch_run", (i, i + 1, kind))?
                .call_method1("get", (i,))?;
        }
        if !bytes.is_none() {
            out.set_item(i, bytes)?;
        }
    }
    Ok(())
}
