//! Cell ownership, projected polylines and per-layer two-frame cache.
use super::shape::unpack;
use numpy::IntoPyArray;
use pyo3::{exceptions::PyException, prelude::*, types::*};
use std::collections::HashSet;

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

// NumPy "U" fields have fixed widths and zero padding. Compare the native
// UCS-4 bytes without decoding (including embedded NULs and lone surrogates).
// Trimming zero bytes is lossless for equality once both sides use native order.
fn id(field: &[u8]) -> &[u8] {
    &field[..field.iter().rposition(|&b| b != 0).map_or(0, |i| i + 1)]
}

#[derive(Default)]
struct EarlierCells(HashSet<Box<[u8]>>);

impl EarlierCells {
    fn extend(&mut self, fields: &[u8], width: usize) {
        for field in fields.chunks_exact(width) {
            let key = id(field);
            if !self.0.contains(key) {
                self.0.insert(key.into());
            }
        }
    }

    fn select(&mut self, fields: &[u8], width: usize) -> Vec<isize> {
        // All duplicates in the first cell owning an ID survive. Only update
        // the index after the complete cell has been tested.
        let rows: Vec<_> = fields
            .chunks_exact(width)
            .enumerate()
            .filter_map(|(i, field)| (!self.0.contains(id(field))).then_some(i as isize))
            .collect();
        for &i in &rows {
            self.0
                .insert(id(&fields[i as usize * width..][..width]).into());
        }
        rows
    }
}

fn column<'py>(
    ids: &Obj<'py>,
    ndarray: &Obj<'py>,
) -> PyResult<Option<(Bound<'py, PyBytes>, usize)>> {
    if !ids.get_type().is(ndarray) || ids.getattr("ndim")?.extract::<usize>()? != 1 {
        return Ok(None);
    }
    let dtype = ids.getattr("dtype")?;
    let width = dtype.getattr("itemsize")?.extract::<usize>()?;
    if width == 0 || !dtype.getattr("kind")?.eq("U")? || !dtype.getattr("isnative")?.is_truthy()? {
        return Ok(None);
    }
    // Snapshot, also for noncontiguous slices. No array borrows span callbacks.
    Ok(Some((ids.call_method0("tobytes")?.cast_into()?, width)))
}

#[pyfunction]
pub(super) fn wp_layer<'py>(
    cx: &Ctx<'py>,
    md: &Obj<'py>,
    keys: &Obj<'py>,
    name: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let np = cx.getattr("np")?;
    let builtins = py.import("builtins")?;
    let ndarray = np.getattr("ndarray")?;
    let out = PyList::empty(py);
    let seen = PyList::empty(py);
    let mut index = Some(EarlierCells::default());
    let kwargs = PyDict::new(py);
    kwargs.set_item("layers", (name,))?;
    kwargs.set_item("kind", "demand")?;
    for key in keys.try_iter()? {
        let key = key?;
        let result = md
            .call_method("cell", (key,), Some(&kwargs))
            .and_then(|cell| cell.getattr("layers"))
            .and_then(|layers| layers.call_method1("get", (name,)));
        let feats = match result {
            Ok(f) => f,
            Err(e) if e.is_instance_of::<PyException>(py) => continue,
            Err(e) => return Err(e),
        };
        if feats.is_none()
            || builtins
                .call_method1("getattr", (&feats, "kind", PyTuple::empty(py)))?
                .len()?
                == 0
        {
            continue;
        }
        let mut ids = builtins.call_method1("getattr", (&feats, "ids", py.None()))?;
        if ids.is_none() {
            out.append((feats, py.None()))?;
            continue;
        }
        if !ids.is_instance(&ndarray)? || !ids.getattr("dtype")?.getattr("kind")?.eq("U")? {
            let strs = PyList::empty(py);
            for item in ids.call_method0("tolist")?.try_iter()? {
                strs.append(item?.str()?)?;
            }
            ids = np.call_method1("asarray", (strs,))?;
        }
        let n = feats.getattr("kind")?.len()?;
        let ids = ids.get_item(builtins.call_method1("slice", (n,))?)?;
        // Keep snapshots of accepted rows for NumPy's multidimensional,
        // non-native and subclass protocols. A one-cell query needs no index.
        if seen.is_empty()
            && ids.get_type().is(&ndarray)
            && ids.getattr("ndim")?.eq(1)?
            && ids.len()? == n
        {
            seen.append(ids.call_method0("copy")?)?;
            out.append((feats, py.None()))?;
            continue;
        }
        let keep = if seen.is_empty() {
            let fresh = np.call_method1("ones", (n, builtins.getattr("bool")?))?;
            np.call_method1("flatnonzero", (fresh,))?
        } else {
            if seen.len() == 1 {
                if let Some((first, width)) = column(&seen.get_item(0)?, &ndarray)? {
                    if let Some(i) = &mut index {
                        i.extend(first.as_bytes(), width);
                    }
                } else {
                    index = None;
                }
            }
            if let (Some(i), Some((bytes, width))) = (&mut index, column(&ids, &ndarray)?) {
                let rows = i.select(bytes.as_bytes(), width);
                rows.into_pyarray(py).into_any()
            } else {
                index = None;
                let all = np.call_method1("concatenate", (&seen,))?;
                let fresh = np
                    .call_method1("isin", (&ids, all))?
                    .call_method0("__invert__")?;
                np.call_method1("flatnonzero", (fresh,))?
            }
        };
        seen.append(ids.get_item(&keep)?)?;
        if keep.len()? == n
            || (!keep.is_empty()?
                && !feats.is_instance(&cx.getattr("mapgeom")?.getattr("Features")?)?)
        {
            out.append((feats, py.None()))?;
        } else if !keep.is_empty()? {
            out.append((feats, keep))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn wp_picked<'py>(
    cx: &Ctx<'py>,
    feats: &Obj<'py>,
    rows: &Obj<'py>,
    at: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if rows.is_none() {
        return Ok(rows.clone());
    }
    let np = cx.getattr("np")?;
    let sel = np.call_method1(
        "zeros",
        (
            feats.getattr("kind")?.len()?,
            cx.py().import("builtins")?.getattr("bool")?,
        ),
    )?;
    sel.set_item(rows, true)?;
    sel.get_item(np.call_method1("asarray", (at, np.getattr("int64")?))?)
}

#[pyfunction]
pub(super) fn wp_memo<'py>(
    _cx: &Ctx<'py>,
    feats: &Obj<'py>,
    name: &Obj<'py>,
    frame: &Obj<'py>,
    make: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = feats.py();
    let memo = feats
        .getattr("__dict__")?
        .call_method1("setdefault", ("_wp_memo", PyDict::new(py)))?;
    let (cache, key) = if frame.is_none() {
        (memo, name.clone())
    } else {
        let per = memo.call_method1("setdefault", (name, PyDict::new(py)))?;
        let key = (
            frame.getattr("lat0")?,
            frame.getattr("lon0")?,
            frame.getattr("h0")?,
        )
            .into_pyobject(py)?;
        (per, key.into_any())
    };
    let got = cache.call_method1("get", (&key,))?;
    if !got.is_none() {
        return Ok(got);
    }
    let value = make.call0()?;
    if !frame.is_none() && cache.len()? >= 2 {
        let oldest = cache.try_iter()?.next().transpose()?;
        cache.call_method1("pop", (oldest, py.None()))?;
    }
    cache.set_item(key, &value)?;
    Ok(value)
}

#[pyfunction]
pub(super) fn wp_layer_lines<'py>(
    cx: &Ctx<'py>,
    frame: &Obj<'py>,
    feats: &Obj<'py>,
) -> PyResult<(Obj<'py>, Bound<'py, PyList>)> {
    let py = cx.py();
    let mg = cx.getattr("mapgeom")?;
    let np = cx.getattr("np")?;
    let int = py.import("builtins")?.getattr("int")?;
    let rings = PyList::empty(py);
    let at = PyList::empty(py);
    for i in 0..feats.getattr("kind")?.len()? {
        if int
            .call1((feats.getattr("kind")?.get_item(i)?,))?
            .ne(mg.getattr("LINE")?)?
        {
            continue;
        }
        for part in feats.call_method1("parts", (i,))?.try_iter()? {
            for ring in part?.try_iter()? {
                let ring = np.call_method1("asarray", (ring?, np.getattr("float64")?))?;
                if ring.len()? >= 2 {
                    rings.append(ring)?;
                    at.append(i)?;
                }
            }
        }
    }
    let lines = if rings.is_empty() {
        rings.into_any()
    } else {
        mg.call_method1("enu_rings", (feats, frame, rings))?
    };
    Ok((lines, at))
}

#[pyfunction]
pub(super) fn wp_polylines<'py>(
    cx: &Ctx<'py>,
    frame: &Obj<'py>,
    layers: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let lines = PyList::empty(cx.py());
    let partial = cx.py().import("functools")?.getattr("partial")?;
    for pair in layers.try_iter()? {
        let [feats, rows] = unpack(&pair?)?;
        let make = partial.call1((cx.getattr("_layer_lines")?, frame, &feats))?;
        let (got, at): (Obj<'_>, Obj<'_>) = cx
            .call_method1("_memo", (&feats, "lines", frame, make))?
            .extract()?;
        let pick = cx.call_method1("_picked", (feats, rows, at))?;
        if pick.is_none() {
            lines.call_method1("extend", (got,))?;
        } else {
            let ix = cx
                .getattr("np")?
                .call_method1("flatnonzero", (pick,))?
                .call_method0("tolist")?;
            for k in ix.try_iter()? {
                lines.append(got.get_item(k?)?)?;
            }
        }
    }
    Ok(lines)
}
