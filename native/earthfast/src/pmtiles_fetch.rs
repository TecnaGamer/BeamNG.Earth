//! PMTiles acquisition. Share the format reader with Mapterhorn and BNWT.
//! The Python executor keeps ownership of network limits, staging and locks.
mod core;
use self::core::{Error, Span};
use crate::pmtiles;
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::collections::HashMap;
type Obj<'py> = Bound<'py, PyAny>;
type Tile = (u8, u64, u64);

#[pyfunction]
fn pmt_mirror_order(
    order: Vec<usize>,
    failed: HashMap<usize, f64>,
    now: f64,
    delay: f64,
) -> Vec<usize> {
    core::order(order, &failed, now, delay)
}

#[pyfunction]
fn pmt_mirror_rank(times: Vec<(usize, Option<f64>)>) -> Vec<usize> {
    core::rank(times)
}

fn error(module: &Obj<'_>, msg: impl Into<String>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        module.call_method1("PmtilesError", (msg.into(),))?,
    ))
}

#[pyfunction]
fn pmt_get<'py>(
    module: &Obj<'py>,
    archive: &Obj<'py>,
    start: u64,
    end: u64,
    kind: &Obj<'py>,
    etag: Option<String>,
    short: bool,
) -> PyResult<(Obj<'py>, String)> {
    let py = module.py();
    let reader = archive.getattr("r")?;
    let mirrors = reader.getattr("mirrors")?;
    let release = reader.getattr("release")?;
    let order = mirrors.call_method1("order", (&release, kind))?;
    let fmt = PyDict::new(py);
    fmt.set_item("release", &release)?;
    fmt.set_item("theme", archive.getattr("theme")?)?;
    let last = end as i128 - 1;
    let mut failure = None;
    for index in order.try_iter()? {
        let index = index?;
        let url =
            module
                .getattr("MIRRORS")?
                .get_item(&index)?
                .call_method("format", (), Some(&fmt))?;
        let headers = PyDict::new(py);
        headers.set_item("Range", format!("bytes={start}-{last}"))?;
        let args = PyDict::new(py);
        args.set_item("headers", headers)?;
        args.set_item("kind", kind)?;
        let fetch = || -> PyResult<_> {
            let response = reader
                .getattr("fetcher")?
                .call_method("get", (&url,), Some(&args))?;
            let body = response.getattr("body")?;
            let n = body.len()? as u64;
            let status = response.getattr("status")?.extract::<u16>()?;
            if !core::valid_response(status, n, end.saturating_sub(start), short) {
                return Err(error(
                    module,
                    format!("{url}: HTTP {status}, {n} bytes for {start}-{last}"),
                )?);
            }
            let tag = response
                .getattr("headers")?
                .call_method1("get", ("etag",))?
                .extract::<Option<String>>()?
                .unwrap_or_default();
            let tag = tag.trim();
            if let Some(expected) = &etag {
                if !tag.is_empty() && tag != expected {
                    archive.call_method0("_reset")?;
                    return Err(PyErr::from_value(module.call_method1(
                        "Changed",
                        (format!(
                            "{url}: ETag {tag}, the cached directories are {expected}"
                        ),),
                    )?));
                }
            }
            Ok((body, tag.to_owned()))
        };
        match fetch() {
            Ok(answer) => return Ok(answer),
            Err(e) if e.is_instance(py, &module.getattr("Changed")?) => return Err(e),
            Err(e) if e.is_instance(py, &module.getattr("netfetch")?.getattr("NotFound")?) => {
                let err = error(
                    module,
                    format!("{url}: not found (release {release} gone?)"),
                )?;
                err.set_cause(py, Some(e));
                return Err(err);
            }
            Err(e) if e.is_instance(py, &module.getattr("_FAILOVER")?) => {
                mirrors.call_method1("failed", (index,))?;
                failure = Some(e);
            }
            Err(e) => return Err(e),
        }
    }
    Err(match failure {
        Some(e) => e,
        None => error(module, "no mirror")?,
    })
}

fn locations<'py>(
    module: &Obj<'py>,
    theme: &Obj<'py>,
    keys: &[Tile],
    dir: Bound<'py, PyBytes>,
    base: u64,
    leaves: &Obj<'py>,
) -> PyResult<Vec<Option<Span>>> {
    let py = module.py();
    let ids = keys
        .iter()
        .map(|&(z, x, y)| {
            if z > 31 {
                return Err(PyValueError::new_err("PMTiles zoom exceeds 31"));
            }
            Ok(pmtiles::tile_id(z, x, y))
        })
        .collect::<PyResult<_>>()?;
    let result = core::locate(
        ids,
        dir,
        base,
        |bytes, requests| {
            let raw = bytes.as_bytes();
            // The immutable directory bytes stay owned by the Python
            // object through this call. Decode once without copying them.
            py.detach(|| -> Result<_, String> {
                let entries = pmtiles::parse_dir(&pmtiles::gunzip(raw)?)?;
                Ok(requests
                    .iter()
                    .map(|&(_, id)| {
                        pmtiles::find(&entries, id).map(|e| (e.offset, e.length, e.run == 0))
                    })
                    .collect())
            })
            .map_err(PyValueError::new_err)
        },
        |spans| leaves.call1((spans,))?.extract(),
    );
    match result {
        Ok(where_) => Ok(where_),
        Err(Error::Callback(e)) => Err(e),
        Err(Error::Depth) => Err(error(
            module,
            format!("{theme}: directories deeper than 4 levels"),
        )?),
        Err(Error::Count) => Err(error(module, "incomplete directory batch")?),
        Err(Error::Offset) => Err(PyOverflowError::new_err("PMTiles data offset overflow")),
    }
}

#[pyfunction]
fn pmt_location<'py>(
    module: &Obj<'py>,
    theme: &Obj<'py>,
    key: Tile,
    root: Bound<'py, PyBytes>,
    base: u64,
    leaves: &Obj<'py>,
) -> PyResult<Option<Span>> {
    Ok(locations(module, theme, &[key], root, base, leaves)?[0])
}

/// A fetch worker drops the full response immediately after extracting
/// its slices. Repeated tiles in a run share one immutable bytes object.
#[pyclass(frozen)]
struct TileRun {
    #[pyo3(get)]
    start: u64,
    #[pyo3(get)]
    end: u64,
    items: Vec<(Tile, u64, u64)>,
}
#[pymethods]
impl TileRun {
    fn split<'py>(&self, body: &Bound<'py, PyBytes>) -> PyResult<Bound<'py, PyDict>> {
        let py = body.py();
        let raw = body.as_bytes();
        let out = PyDict::new(py);
        let mut previous: Option<(u64, u64, Bound<'py, PyBytes>)> = None;
        for &(key, offset, len) in &self.items {
            if let Some((a, b, bytes)) = &previous {
                if (*a, *b) == (offset, len) {
                    out.set_item(key, bytes)?;
                    continue;
                }
            }
            let lo = (offset - self.start) as usize;
            let hi = lo + len as usize;
            let bytes = if lo == 0 && hi == raw.len() {
                body.clone()
            } else {
                PyBytes::new(
                    py,
                    raw.get(lo..hi)
                        .ok_or_else(|| PyValueError::new_err("short PMTiles response"))?,
                )
            };
            out.set_item(key, &bytes)?;
            previous = Some((offset, len, bytes));
        }
        Ok(out)
    }
}

#[pyfunction]
fn pmt_fetch<'py>(
    module: &Obj<'py>,
    archive: &Obj<'py>,
    keys: Vec<Tile>,
    root: Bound<'py, PyBytes>,
    base: u64,
    gap: u64,
    leaves: &Obj<'py>,
    fetch: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = module.py();
    let theme = archive.getattr("theme")?;
    let spans = locations(module, &theme, &keys, root, base, leaves)?;
    let out = PyDict::new(py);
    let empty = PyBytes::new(py, b"");
    for (key, span) in keys.iter().zip(&spans) {
        if span.is_none() {
            out.set_item(key, &empty)?;
        }
    }
    let runs = core::plan(&spans, gap, pmtiles::ranges);
    let work = PyList::empty(py);
    for (start, end, indices) in runs {
        let items = indices
            .into_iter()
            .map(|i| {
                let (pos, len) = spans[i].expect("plan contains only present tiles");
                (keys[i], pos, len)
            })
            .collect();
        work.append(TileRun { start, end, items })?;
    }
    for part in fetch.call1((work,))?.try_iter()? {
        out.update(part?.cast()?)?;
    }
    // Never publish partial results if any range read failed.
    let reader = archive.getattr("r")?;
    let write = module.getattr("_write")?;
    for k in keys {
        let bytes = out.as_any().get_item(k)?;
        write.call1((archive.call_method1("_tile_path", k)?, &bytes))?;
        reader.call_method1("mem_put", ((&theme, k), bytes))?;
    }
    Ok(out)
}

/// Called outside the archive lock. The reader maintains its own LRU lock.
fn cached<'py>(
    archive: &Obj<'py>,
    reader: &Obj<'py>,
    theme: &Obj<'py>,
    key: Tile,
    read: &Obj<'py>,
    remember: bool,
) -> PyResult<Obj<'py>> {
    let b = reader.call_method1("mem_get", ((theme, key),))?;
    if !b.is_none() {
        return Ok(b);
    }
    let b = read.call1((archive.call_method1("_tile_path", key)?,))?;
    if remember && !b.is_none() {
        reader.call_method1("mem_put", ((theme, key), &b))?;
    }
    Ok(b)
}

#[pyfunction]
fn pmt_cached<'py>(
    archive: &Obj<'py>,
    keys: &Obj<'py>,
    read: &Obj<'py>,
) -> PyResult<(Bound<'py, PyDict>, Vec<Tile>)> {
    let mut keys = keys
        .try_iter()?
        .map(|k| k?.extract())
        .collect::<PyResult<Vec<Tile>>>()?;
    keys.sort_unstable();
    keys.dedup();
    let reader = archive.getattr("r")?;
    let theme = archive.getattr("theme")?;
    let out = PyDict::new(archive.py());
    let mut missing = Vec::new();
    for key in keys {
        let bytes = cached(archive, &reader, &theme, key, read, true)?;
        if bytes.is_none() {
            missing.push(key)
        } else {
            out.set_item(key, bytes)?;
        }
    }
    Ok((out, missing))
}

type Waiters<'py> = Vec<(Tile, Obj<'py>)>;

/// The archive lock covers ownership changes only. Never hold it during
/// directory reads, tile requests or waits for a concurrent owner.
#[pyfunction]
fn pmt_claim<'py>(
    inflight: &Bound<'py, PyDict>,
    todo: Vec<Tile>,
    event: &Obj<'py>,
) -> PyResult<(Vec<Tile>, Waiters<'py>)> {
    let mut mine = Vec::new();
    let mut theirs = Vec::new();
    for key in todo {
        if let Some(ev) = inflight.get_item(key)? {
            theirs.push((key, ev));
        } else {
            inflight.set_item(key, event.call0()?)?;
            mine.push(key);
        }
    }
    Ok((mine, theirs))
}

#[pyfunction]
fn pmt_wait<'py>(
    archive: &Obj<'py>,
    waiters: Waiters<'py>,
    kind: &Obj<'py>,
    read: &Obj<'py>,
    out: &Bound<'py, PyDict>,
) -> PyResult<()> {
    let reader = archive.getattr("r")?;
    let theme = archive.getattr("theme")?;
    for (key, ev) in waiters {
        ev.call_method1("wait", (120.,))?;
        let mut bytes = cached(archive, &reader, &theme, key, read, false)?;
        if bytes.is_none() {
            bytes = archive
                .call_method1("_fetch", (vec![key], kind))?
                .get_item(key)?;
        }
        out.set_item(key, bytes)?;
    }
    Ok(())
}

#[pyfunction]
fn pmt_root<'py>(
    module: &Obj<'py>,
    archive: &Obj<'py>,
    head: &Bound<'py, PyBytes>,
    meta: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<(Bound<'py, PyDict>, Obj<'py>, Obj<'py>)> {
    let h = pmtiles::pmt_header(head.py(), head.as_bytes())?;
    let field = |key: &str| h.as_any().get_item(key)?.extract::<u64>();
    let (internal, tile, format) = (
        field("internal_compression")?,
        field("tile_compression")?,
        field("tile_type")?,
    );
    if !matches!(internal, 1 | 2) || !matches!(tile, 1 | 2) || format != 1 {
        let theme = archive.getattr("theme")?;
        return Err(error(
            module,
            format!("{theme}: unsupported archive (compression {internal}/{tile}, type {format})"),
        )?);
    }
    let start = field("root_offset")?;
    let end = start
        .checked_add(field("root_length")?)
        .ok_or_else(|| PyOverflowError::new_err("PMTiles root offset overflow"))?;
    let etag = meta.call_method1("get", ("etag",))?;
    let root = if end <= head.as_bytes().len() as u64 {
        PyBytes::new(head.py(), &head.as_bytes()[start as usize..end as usize]).into_any()
    } else {
        archive
            .call_method1("_get", (start, end, kind, &etag))?
            .get_item(0)?
    };
    Ok((
        h,
        root,
        if etag.is_truthy()? {
            etag
        } else {
            head.py().None().into_bound(head.py())
        },
    ))
}

#[pyfunction]
fn pmt_cache_put(reader: &Obj<'_>, k: &Obj<'_>, body: &Obj<'_>, mb: f64) -> PyResult<()> {
    let mem = reader.getattr("_mem")?;
    let mut size: usize = reader.getattr("_mem_bytes")?.extract()?;
    let old = mem.call_method1("pop", (k, reader.py().None()))?;
    if !old.is_none() {
        size = size.saturating_sub(old.len()?);
    }
    mem.set_item(k, body)?;
    size += body.len()?;
    if size as f64 > mb * 1e6 {
        let args = PyDict::new(reader.py());
        args.set_item("last", false)?;
        while size as f64 > mb * 1e6 && mem.len()? > 1 {
            size = size.saturating_sub(
                mem.call_method("popitem", (), Some(&args))?
                    .get_item(1)?
                    .len()?,
            );
        }
    }
    reader.setattr("_mem_bytes", size)
}

#[pyfunction]
fn pmt_prefetch(
    reader: &Obj<'_>,
    needs: &Obj<'_>,
    layers: &Obj<'_>,
    kind: &Obj<'_>,
) -> PyResult<usize> {
    let want = PyDict::new(reader.py());
    for pair in needs.try_iter()? {
        let (cell, layer): (Obj<'_>, Obj<'_>) = pair?.extract()?;
        if !layers.contains(&layer)? {
            continue;
        }
        let (theme, tiles): (Obj<'_>, Obj<'_>) =
            reader.call_method1("tiles_for", (layer, cell))?.extract()?;
        if let Some(existing) = want.get_item(&theme)? {
            existing.call_method1("update", (tiles,))?;
        } else {
            want.set_item(theme, tiles)?;
        }
    }
    let mut n = 0;
    for (theme, ts) in want.iter() {
        reader
            .call_method1("archive", (theme,))?
            .call_method1("tiles", (&ts, kind))?;
        n += ts.len()?;
    }
    Ok(n)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PMT_FETCH_ABI", 1)?;
    m.add_function(wrap_pyfunction!(pmt_root, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_cached, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_claim, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_wait, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_mirror_order, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_mirror_rank, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_get, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_location, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_fetch, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_cache_put, m)?)?;
    m.add_function(wrap_pyfunction!(pmt_prefetch, m)?)
}
