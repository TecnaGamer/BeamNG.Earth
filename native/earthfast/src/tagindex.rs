//! Compact rail and lane tag indexes from OpenStreetMap shards.
mod core;
use pyo3::{exceptions::*, intern, prelude::*, types::*};
type Obj<'py> = Bound<'py, PyAny>;

// Ways keeps the actual tag objects. In particular, repeated lookups on
// identical tag sets must return the same object, not a newly decoded dict.
fn wa_decimal_id(value: &Obj<'_>) -> Option<i64> {
    core::wa_decimal(value.cast_exact::<PyString>().ok()?.to_str().ok()?)
}

// Numeric JSON keys and plain text tags are the large weekly shard case.
// Retain the value directly, avoiding Python ints and a tuple of pairs per
// way. Fingerprints only select candidates. Equality decides every reuse.
fn wa_plain<'py>(ways: &Obj<'py>) -> PyResult<Option<Vec<(i64, u64, Obj<'py>)>>> {
    let Ok(dict) = ways.cast_exact::<PyDict>() else {
        return Ok(None);
    };
    if dict.len() > i32::MAX as usize {
        return Ok(None);
    }
    let mut work = Vec::with_capacity(dict.len());
    for (key, tags) in dict.iter() {
        let Some(id) = wa_decimal_id(&key) else {
            return Ok(None);
        };
        let Ok(fields) = tags.cast_exact::<PyDict>() else {
            return Ok(None);
        };
        let mut sig = 0u64;
        for (k, v) in fields.iter() {
            if !k.is_exact_instance_of::<PyString>() || !v.is_exact_instance_of::<PyString>() {
                return Ok(None);
            }
            sig ^= (k.hash()? as u64)
                .rotate_left(23)
                .wrapping_add(v.hash()? as u64);
        }
        work.push((id, sig, tags));
    }
    work.sort_by_key(|row| row.0);
    Ok(Some(work))
}

#[pyfunction]
fn rt_ways_init<'py>(ctx: &Obj<'py>, m: &Obj<'py>, ways: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    let tags = PyList::empty(py);
    if let Some(work) = wa_plain(ways)? {
        let mut ids = Vec::with_capacity(work.len());
        let mut idx = Vec::with_capacity(work.len());
        let mut heads = std::collections::HashMap::new();
        let mut next = Vec::new();
        for (id, sig, t) in work {
            let head = heads.entry(sig).or_insert(None);
            let mut candidate = *head;
            let row = loop {
                match candidate {
                    Some(n) if tags.get_item(n)?.eq(&t)? => break n,
                    Some(n) => candidate = next[n],
                    None => {
                        let n = tags.len();
                        tags.append(t)?;
                        next.push(*head);
                        *head = Some(n);
                        break n;
                    }
                }
            };
            ids.push(id);
            idx.push(row as i32);
        }
        m.setattr("ids", numpy::PyArray1::from_slice(py, &ids))?;
        m.setattr("idx", numpy::PyArray1::from_slice(py, &idx))?;
    } else {
        // General mappings may run comparisons and custom integer or repr
        // hooks. Preserve ordering, including deferring int64 overflow until
        // after all tag signatures have been obtained.
        let at = PyDict::new(py);
        let ids = PyList::empty(py);
        let idx = PyList::empty(py);
        let int = py.get_type::<PyInt>();
        let sorted = py.import("builtins")?.getattr("sorted")?;
        let kw = PyDict::new(py);
        kw.set_item("key", &int)?;
        let order = sorted.call((ways,), Some(&kw))?;
        for k in order.try_iter()? {
            let k = k?;
            let value = ways.get_item(&k)?;
            let sig = if value.is_instance(&py.get_type::<PyDict>())? {
                let pairs = sorted.call1((value.call_method0("items")?,))?;
                py.get_type::<PyTuple>().call1((pairs,))?
            } else {
                ("", value.repr()?).into_pyobject(py)?.into_any()
            };
            let n = match at.get_item(&sig)? {
                Some(n) => n.extract::<usize>()?,
                None => {
                    let n = tags.len();
                    at.set_item(sig, n)?;
                    tags.append(value)?;
                    n
                }
            };
            ids.append(int.call1((k,))?)?;
            idx.append(n)?;
        }
        let np = ctx.getattr("np")?;
        m.setattr(
            "ids",
            np.call_method1("array", (ids, np.getattr("int64")?))?,
        )?;
        m.setattr(
            "idx",
            np.call_method1("array", (idx, np.getattr("int32")?))?,
        )?;
    }
    m.setattr("tags", tags)
}

fn wa_digits(key: &Obj<'_>) -> PyResult<bool> {
    if let Ok(text) = key.cast_exact::<PyString>() {
        if let Ok(s) = text.to_str() {
            if s.is_ascii() {
                return Ok(!s.is_empty() && s.as_bytes().iter().all(u8::is_ascii_digit));
            }
        }
    }
    Ok(key.is_instance(&key.py().get_type::<PyString>())?
        && key.call_method0("isdigit")?.is_truthy()?)
}

#[pyfunction]
fn rt_ways_of<'py>(ctx: &Obj<'py>, ways: &Obj<'py>) -> PyResult<Obj<'py>> {
    if ways.is_instance(&ctx.py().get_type::<PyDict>())? {
        for key in ways.try_iter()? {
            if !wa_digits(&key?)? {
                return Ok(ways.clone());
            }
        }
        return ctx.call_method1("Ways", (ways,));
    }
    Ok(ways.clone())
}

// Narrow the NumPy borrows to the actual binary search. No Python calls
// execute while holding the two slices, even when a caller supplies hooks.
fn wa_lookup<T>(
    ids: &Obj<'_>,
    idx: &Obj<'_>,
    lookup: impl FnOnce(&[i64], &[i32]) -> T,
) -> Option<T> {
    use numpy::PyArrayMethods;
    let ids = ids
        .cast::<numpy::PyArray1<i64>>()
        .ok()?
        .try_readonly()
        .ok()?;
    let rows = idx
        .cast::<numpy::PyArray1<i32>>()
        .ok()?
        .try_readonly()
        .ok()?;
    let (ids, rows) = (ids.as_slice().ok()?, rows.as_slice().ok()?);
    if ids.len() != rows.len() {
        return None;
    }
    Some(lookup(ids, rows))
}

#[pyfunction]
fn rt_ways_row<'py>(ctx: &Obj<'py>, m: &Obj<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let int = py.get_type::<PyInt>();
    let k = match int.call1((key,)) {
        Ok(k) => k,
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            return Ok((-1i32).into_pyobject(py)?.into_any())
        }
        Err(e) => return Err(e),
    };
    let ids = m.getattr(intern!(py, "ids"))?;
    let idx = m.getattr(intern!(py, "idx"))?;
    if let Ok(v) = k.extract::<i64>() {
        if let Some(row) = wa_lookup(&ids, &idx, |a, b| core::wa_row(a, b, v)) {
            return Ok(row.unwrap_or(-1).into_pyobject(py)?.into_any());
        }
    }
    // Nonstandard NumPy views and Python's arbitrary precision integers.
    let i = ctx
        .getattr("np")?
        .call_method1("searchsorted", (&ids, &k))?
        .extract::<usize>()?;
    if i < ids.len()? && ids.get_item(i)?.eq(k)? {
        return int.call1((idx.get_item(i)?,));
    }
    Ok((-1i32).into_pyobject(py)?.into_any())
}

#[pyfunction]
fn rt_ways_rows_of<'py>(
    ctx: &Obj<'py>,
    m: &Obj<'py>,
    codes: &Obj<'py>,
    records: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let rows = ctx.getattr(intern!(py, "fast"))?.call_method1(
        intern!(py, "way_tag_rows"),
        (
            codes,
            m.getattr(intern!(py, "ids"))?,
            m.getattr(intern!(py, "idx"))?,
        ),
    )?;
    let ask: Vec<_> = {
        let raw = rows.extract::<numpy::PyReadonlyArray1<i64>>()?;
        raw.as_slice()?
            .iter()
            .enumerate()
            .filter_map(|(i, &v)| (v == -2).then_some(i))
            .collect()
    };
    if ask.is_empty() {
        return Ok(rows);
    }
    let int = py.get_type::<PyInt>();
    let np = ctx.getattr("np")?;
    for i in ask {
        let w = ctx.call_method1("way_id", (records.get_item(i)?.str()?,))?;
        if w.is_truthy()? && w.call_method0("isdigit")?.is_truthy()? {
            // The singleton cast checks NumPy's exact platform overflow.
            let k = np
                .call_method1(
                    "array",
                    (PyList::new(py, [int.call1((w,))?])?, np.getattr("int64")?),
                )?
                .get_item(0)?;
            if k.ge(0)? {
                rows.set_item(i, m.call_method1("row", (int.call1((k,))?,))?)?;
                continue;
            }
        }
        rows.set_item(i, -1)?;
    }
    Ok(rows)
}

#[pyfunction]
fn rt_ways_get_many<'py>(ctx: &Obj<'py>, m: &Obj<'py>, keys: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let mut wanted = Vec::new();
    let mut overflow = None;
    for key in keys.try_iter()? {
        let key = key?;
        if let Some(k) = wa_decimal_id(&key) {
            wanted.push(k);
        } else if wa_digits(&key)? {
            let k = py.get_type::<PyInt>().call1((key,))?;
            match k.extract::<i64>() {
                Ok(n) => wanted.push(n),
                Err(_) if overflow.is_none() => overflow = Some(k),
                Err(_) => (),
            }
        } else {
            wanted.push(-1);
        }
    }
    // A later Unicode conversion error takes precedence over an earlier
    // integer outside int64, just as in a list converted after iteration.
    if let Some(k) = overflow {
        let np = ctx.getattr("np")?;
        np.call_method1("array", (PyList::new(py, [k])?, np.getattr("int64")?))?;
    }
    let ids = m.getattr(intern!(py, "ids"))?;
    let out = PyList::empty(py);
    if wanted.is_empty() || ids.len()? == 0 {
        return Ok(PyList::new(py, wanted.iter().map(|_| py.None()))?.into_any());
    }
    let idx = m.getattr(intern!(py, "idx"))?;
    let tags = m.getattr(intern!(py, "tags"))?;
    if let Some(found) = wa_lookup(&ids, &idx, |a, b| core::wa_many(a, b, &wanted)) {
        for r in found {
            match r {
                Some(row) => out.append(tags.get_item(row)?)?,
                None => out.append(py.None())?,
            }
        }
    } else {
        let np = ctx.getattr("np")?;
        let ks = numpy::PyArray1::from_vec(py, wanted);
        let loc = np.call_method1("searchsorted", (&ids, &ks))?;
        let indices = np.call_method1("minimum", (loc, ids.len()? - 1))?;
        let hit = ids
            .get_item(&indices)?
            .rich_compare(&ks, pyo3::basic::CompareOp::Eq)?;
        for (i, h) in indices
            .call_method0("tolist")?
            .try_iter()?
            .zip(hit.call_method0("tolist")?.try_iter()?)
        {
            if h?.is_truthy()? {
                out.append(tags.get_item(idx.get_item(i?)?)?)?;
            } else {
                out.append(py.None())?;
            }
        }
    }
    Ok(out.into_any())
}

// The normal source is JSON. Keep the Python unpacking contract for custom mappings.
fn ru_pair<'py>(item: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if let Ok(pair) = item.cast_exact::<PyTuple>() {
        if pair.len() == 2 {
            return Ok((pair.get_item(0)?, pair.get_item(1)?));
        }
    }
    let mut it = item.try_iter().map_err(|err| {
        if err.is_instance_of::<PyTypeError>(item.py()) {
            PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                item.get_type()
                    .name()
                    .map(|s| s.to_string())
                    .unwrap_or_default()
            ))
        } else {
            err
        }
    })?;
    let missing =
        |n| PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"));
    let a = it.next().transpose()?.ok_or_else(|| missing(0))?;
    let b = it.next().transpose()?.ok_or_else(|| missing(1))?;
    if it.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((a, b))
}

fn ru_append(ctx: &Obj<'_>, got: &Obj<'_>, value: i32, rows: &mut Vec<(i64, i32)>) -> PyResult<()> {
    let start = rows.len();
    if let Ok(deltas) = got.cast_exact::<PyList>() {
        rows.reserve(deltas.len());
        for item in deltas.iter() {
            if item.is_exact_instance_of::<PyInt>() {
                if let Ok(d) = item.extract::<i64>() {
                    core::ru_push(rows, start, value, d);
                    continue;
                }
            }
            // A bad element invalidates the entire list, even if an earlier
            // integer was too big to convert. Validate before reporting overflow.
            rows.truncate(start);
            break;
        }
        if rows.len() - start == deltas.len() {
            return Ok(());
        }
    } else if !got.is_instance_of::<PyList>() {
        return Ok(());
    }
    for item in got.try_iter()? {
        let item = item?;
        if !item.is_instance_of::<PyInt>() || item.is_instance_of::<PyBool>() {
            return Ok(());
        }
    }
    if !got.is_truthy()? {
        return Ok(());
    }
    // Let NumPy apply its exact conversion and error policy for subclasses and overflows.
    let np = ctx.getattr("np")?;
    let array = np.call_method1("array", (got, np.getattr("int64")?))?;
    let sums = np
        .call_method1("cumsum", (array,))?
        .extract::<numpy::PyReadonlyArray1<'_, i64>>()?;
    rows.extend(sums.as_slice()?.iter().map(|&id| (id, value)));
    Ok(())
}

#[pyfunction]
fn rt_rules_init<'py>(ctx: &Obj<'py>, table: &Obj<'py>, rules: &Obj<'py>) -> PyResult<()> {
    use numpy::{PyArray1, PyArrayMethods};
    let py = ctx.py();
    let keys = PyDict::new(py);
    table.setattr(intern!(py, "keys"), &keys)?;
    for item in rules.call_method0(intern!(py, "items"))?.try_iter()? {
        let (key, by) = ru_pair(&item?)?;
        if !by.is_instance_of::<PyDict>() {
            continue;
        }
        let values = PyList::empty(py);
        let mut rows = Vec::new();
        for entry in by.call_method0(intern!(py, "items"))?.try_iter()? {
            let (value, deltas) = ru_pair(&entry?)?;
            let start = rows.len();
            let slot = i32::try_from(values.len())
                .map_err(|_| PyOverflowError::new_err("too many rule values"))?;
            ru_append(ctx, &deltas, slot, &mut rows)?;
            if rows.len() != start {
                values.append(value)?;
            }
        }
        core::ru_order(&mut rows);
        let ids = PyArray1::<i64>::zeros(py, rows.len(), false);
        let idx = PyArray1::<i32>::zeros(py, rows.len(), false);
        {
            let mut a = ids.readwrite();
            let mut b = idx.readwrite();
            let ids = a.as_slice_mut()?;
            let idx = b.as_slice_mut()?;
            for (i, (id, slot)) in rows.into_iter().enumerate() {
                ids[i] = id;
                idx[i] = slot;
            }
        }
        keys.set_item(key, (ids, idx, values))?;
    }
    Ok(())
}

fn ru_queries(ctx: &Obj<'_>, ids: &Obj<'_>) -> PyResult<Vec<i64>> {
    let py = ctx.py();
    let mut out = Vec::with_capacity(ids.cast_exact::<PyList>().map_or(0, |v| v.len()));
    let mut overflow = None;
    for item in ids.try_iter()? {
        let k = item?;
        if let Ok(s) = k.cast_exact::<PyString>() {
            if let Ok(s) = s.to_str() {
                // Most OSM way IDs are short decimal ASCII. For long or
                // Unicode strings retain Python's digit and int conversion rules.
                if s.len() <= 18 && s.is_ascii() {
                    out.push(if !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()) {
                        s.bytes().fold(0i64, |n, b| n * 10 + i64::from(b - b'0'))
                    } else {
                        -1
                    });
                    continue;
                }
            }
        }
        if !k.is_instance_of::<PyString>()
            || !k.call_method0(intern!(py, "isdigit"))?.is_truthy()?
        {
            out.push(-1);
            continue;
        }
        let n = py.get_type::<PyInt>().call1((k,))?;
        match n.extract::<i64>() {
            Ok(x) => out.push(x),
            Err(e) if e.is_instance_of::<PyOverflowError>(py) => {
                // Python completes all int() calls before NumPy converts any
                // of the results. A later converter may itself raise first.
                overflow.get_or_insert(n);
            }
            Err(e) => return Err(e),
        }
    }
    if let Some(n) = overflow {
        let np = ctx.getattr("np")?;
        np.call_method1("array", (PyList::new(py, [n])?, np.getattr("int64")?))?;
        return Err(PyOverflowError::new_err("way ID outside int64"));
    }
    Ok(out)
}

#[pyfunction]
fn rt_rules_get_many<'py>(
    ctx: &Obj<'py>,
    table: &Obj<'py>,
    key: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    use numpy::PyReadonlyArray1;
    let py = ctx.py();
    let got = table
        .getattr(intern!(py, "keys"))?
        .call_method1(intern!(py, "get"), (key,))?;
    let requested = ru_queries(ctx, ids)?;
    if got.is_none() || got.get_item(0)?.len()? == 0 || requested.is_empty() {
        return Ok(PyList::new(py, (0..requested.len()).map(|_| py.None()))?.into_any());
    }
    let at = got.get_item(0)?.extract::<PyReadonlyArray1<'_, i64>>()?;
    let idx = got.get_item(1)?.extract::<PyReadonlyArray1<'_, i32>>()?;
    let values = got.get_item(2)?.cast_into::<PyList>()?;
    let copy;
    let at = match at.as_slice() {
        Ok(ids) => ids,
        Err(_) => {
            copy = at.as_array().iter().copied().collect::<Vec<_>>();
            &copy
        }
    };
    let idx = idx.as_array();
    let result = PyList::empty(py);
    for id in requested {
        if let Some(i) = core::ru_find(at, id) {
            let slot = *idx
                .get(i)
                .ok_or_else(|| PyIndexError::new_err("invalid rule index"))?;
            result.append(values.get_item(slot as usize)?)?;
        } else {
            result.append(py.None())?;
        }
    }
    Ok(result.into_any())
}

fn xs_field<'py>(doc: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    let value = doc.call_method1("get", (key,))?;
    if value.is_truthy()? {
        Ok(value)
    } else {
        Ok(PyTuple::empty(doc.py()).into_any())
    }
}

#[pyfunction]
fn rt_xsec_init<'py>(ctx: &Obj<'py>, table: &Obj<'py>, doc: &Obj<'py>) -> PyResult<()> {
    let py = ctx.py();
    let keys = xs_field(doc, "keys")?
        .try_iter()?
        .map(|v| v?.str())
        .collect::<PyResult<Vec<_>>>()?;
    let sets = PyList::empty(py);
    for row in xs_field(doc, "sets")?.try_iter()? {
        let tags = PyDict::new(py);
        for (key, value) in keys.iter().zip(row?.try_iter()?) {
            let value = value?;
            if !value.is_none() {
                tags.set_item(key, value.str()?)?;
            }
        }
        sets.append(tags)?;
    }
    table.setattr("sets", &sets)?;
    // NumPy defines the int64 coercions, flattening and wrapping prefix sum
    // used by the shard format. Preserve partial state on a conversion error.
    let np = ctx.getattr("np")?;
    let dtype = np.getattr("int64")?;
    let deltas = np.call_method1("asarray", (xs_field(doc, "ids")?, &dtype))?;
    let ids = np.call_method1("cumsum", (deltas,))?;
    table.setattr("ids", &ids)?;
    let index = np.call_method1("asarray", (xs_field(doc, "set")?, &dtype))?;
    table.setattr("set", &index)?;
    let len = index.len()?;
    if ids.len()? != len
        || (len != 0
            && (index.call_method0("min")?.lt(0)? || index.call_method0("max")?.ge(sets.len())?))
    {
        let empty_ids = np.call_method1("zeros", (0, &dtype))?;
        let empty_index = np.call_method1("zeros", (0, &dtype))?;
        table.setattr("ids", empty_ids)?;
        table.setattr("set", empty_index)?;
    }
    Ok(())
}

// A cell slice supplies sorted Python ints. LaneTags.join supplies decimal
// strings or None. Keep non-standard objects on the full coercion path.
fn xs_plain_id(w: &Obj<'_>) -> Option<i64> {
    if w.is_exact_instance_of::<PyInt>() {
        return w.extract::<i64>().ok();
    }
    let text = w.cast_exact::<PyString>().ok()?.to_str().ok()?;
    if text.is_empty() || text.len() > 18 || !text.as_bytes().iter().all(u8::is_ascii_digit) {
        return None;
    }
    text.parse().ok()
}

fn xs_fast_row(ids: &Obj<'_>, w: &Obj<'_>) -> Option<Option<usize>> {
    use numpy::{PyArray1, PyArrayMethods};
    let key = xs_plain_id(w)?;
    let a = ids.cast::<PyArray1<i64>>().ok()?.try_readonly().ok()?;
    Some(core::xs_first(a.as_slice().ok()?, key))
}

#[pyfunction]
fn rt_xsec_get_many<'py>(ctx: &Obj<'py>, table: &Obj<'py>, query: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    let out = PyList::empty(py);
    let integer = py.get_type::<PyInt>();
    for value in query.try_iter()? {
        let w = value?;
        if w.is_none() {
            out.append(py.None())?;
            continue;
        }
        let ids = table.getattr(intern!(py, "ids"))?;
        if ids.len()? == 0 {
            out.append(py.None())?;
            continue;
        }
        let row = match xs_fast_row(&ids, &w) {
            Some(row) => row,
            None => {
                // Out-of-range integers, strided views and arbitrary __int__
                // hooks must retain NumPy's coercions and Python callback order.
                let j = ctx
                    .getattr("np")?
                    .call_method1("searchsorted", (&ids, integer.call1((&w,))?))?
                    .extract::<usize>()?;
                if j < table.getattr("ids")?.len()?
                    && integer
                        .call1((table.getattr("ids")?.get_item(j)?,))?
                        .eq(integer.call1((&w,))?)?
                {
                    Some(j)
                } else {
                    None
                }
            }
        };
        if let Some(j) = row {
            let sets = table.getattr(intern!(py, "sets"))?;
            let index = table.getattr(intern!(py, "set"))?;
            let slot = xs_slot(&index, j);
            let tags = match slot {
                Some(i) => sets.get_item(i)?,
                None => sets.get_item(integer.call1((index.get_item(j)?,))?)?,
            };
            out.append(tags)?;
        } else {
            out.append(py.None())?;
        }
    }
    Ok(out.into_any())
}

fn xs_slot(index: &Obj<'_>, j: usize) -> Option<i64> {
    use numpy::{PyArray1, PyArrayMethods};
    let a = index.cast::<PyArray1<i64>>().ok()?.try_readonly().ok()?;
    a.as_slice().ok()?.get(j).copied()
}

#[pyfunction]
fn rt_xsec_table<'py>(ctx: &Obj<'py>, shard: &Obj<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = ctx.py();
    if shard.is_instance_of::<PyDict>() {
        let cached = shard.call_method1("get", ("_xsec_obj",))?;
        if !cached.is_none() {
            return Ok(cached);
        }
        let doc = shard.call_method1("get", ("xsec",))?;
        if doc.is_instance_of::<PyDict>() {
            let loaded = ctx.call_method1("XsecTable", (doc,))?;
            shard.set_item("_xsec_obj", &loaded)?;
            return Ok(loaded);
        }
    }
    if key.is_none() {
        return Ok(py.None().into_bound(py));
    }
    // The build's identity (its manifest's digest) is part of the slot: another build is another table.
    let built = ctx.call_method0("xsec_identity")?;
    if built.is_none() {
        return Ok(py.None().into_bound(py));
    }
    let root = ctx.getattr("XSEC_DIR")?;
    let shift = key.getattr("z")?.sub(ctx.getattr("SHARD_ZOOM")?)?;
    let x = key.getattr("x")?.rshift(&shift)?;
    let y = key.getattr("y")?.rshift(&shift)?;
    let cache = ctx.getattr("_XSEC_LOCAL")?;
    let slot = (&built, &x, &y);
    if !cache.contains(slot)? {
        let read = || -> PyResult<Obj<'py>> {
            let name = intern!(py, "{}.json.gz").call_method1("format", (&y,))?;
            let path = ctx
                .getattr("os")?
                .getattr("path")?
                .call_method1("join", (&root, x.str()?, name))?;
            let shard = ctx.call_method1("_rt_xsec_read", (path,))?;
            let bad = || PyValueError::new_err("invalid local cross-section shard");
            let shard = shard.cast::<PyDict>().map_err(|_| bad())?;
            match shard.get_item("xsec")? {
                None => Ok(py.None().into_bound(py)),
                Some(doc) if doc.is_instance_of::<PyDict>() => {
                    ctx.call_method1("XsecTable", (doc,))
                }
                Some(_) => Err(bad()),
            }
        };
        let value = match read() {
            Ok(value) => value,
            // A regional build omits its empty cells: absent is empty for this build.
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => py.None().into_bound(py),
            // A bad shard is not kept: a revisit fault, and the next join reads it again.
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyEOFError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyTypeError>(py) =>
            {
                py.import("revisit")?.call_method0("fault")?;
                ctx.getattr("log")?.call_method1(
                    "debug",
                    ("local lane cross-sections %s/%s: %s", &x, &y, e.value(py)),
                )?;
                return Ok(py.None().into_bound(py));
            }
            Err(e) => return Err(e),
        };
        cache.set_item(slot, value)?;
    }
    cache.get_item(slot)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TAG_INDEX_ABI", 1)?;
    m.add("XSEC_TABLE_ABI", 1)?; // (rt_xsec_table by build identity, faults on a bad shard; railtags.xsec_table checks it)
    m.add_function(wrap_pyfunction!(rt_ways_init, m)?)?;
    m.add_function(wrap_pyfunction!(rt_ways_of, m)?)?;
    m.add_function(wrap_pyfunction!(rt_ways_row, m)?)?;
    m.add_function(wrap_pyfunction!(rt_ways_rows_of, m)?)?;
    m.add_function(wrap_pyfunction!(rt_ways_get_many, m)?)?;
    m.add_function(wrap_pyfunction!(rt_rules_init, m)?)?;
    m.add_function(wrap_pyfunction!(rt_rules_get_many, m)?)?;
    m.add_function(wrap_pyfunction!(rt_xsec_init, m)?)?;
    m.add_function(wrap_pyfunction!(rt_xsec_get_many, m)?)?;
    m.add_function(wrap_pyfunction!(rt_xsec_table, m)?)?;
    Ok(())
}
