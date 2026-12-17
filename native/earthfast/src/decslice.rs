//! The decision archives' digests for server/decisions.py (tq567): Python values into decslice_core's `Val` (as
//! json's C encoder reads them: None, True / False, str, int, float, list / tuple, dict; subclasses by their base's
//! data), the node index as a Python object (decisions keeps one per shard, LRU of 8), and the dec_* functions.
//! decisions.SLICE_NATIVE names the module version they need (fast.require).
use pyo3::exceptions::{PyIndexError, PyOverflowError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::decslice_core::{self as core, NodeIndex, PStr, ShardReads, Val, E, MAX_DEPTH};

fn err(e: E) -> PyErr {
    match e {
        E::Type(m) => PyTypeError::new_err(m),
        E::Value(m) => PyValueError::new_err(m),
        E::Index(m) => PyIndexError::new_err(m),
        E::Overflow(m) => PyOverflowError::new_err(m),
        E::Recursion(m) => PyRecursionError::new_err(m),
    }
}

fn pstr(s: &Bound<'_, PyString>) -> PyResult<PStr> {
    if let Ok(t) = s.to_str() {
        return Ok(PStr::U(t.to_string()));
    }
    // (lone surrogates: the code points as Python holds them)
    let b = s.call_method1("encode", ("utf-32-le", "surrogatepass"))?;
    let b = b.cast::<PyBytes>()?.as_bytes();
    Ok(PStr::Cp(b.chunks_exact(4).map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]])).collect()))
}

fn type_of(v: &Bound<'_, PyAny>) -> String {
    v.get_type().name().map(|n| n.to_string()).unwrap_or_else(|_| "object".into())
}

/// v as json's encoder sees it (in its order of checks); errors only from Python itself (a dict's items(), a str).
pub fn to_val(v: &Bound<'_, PyAny>, depth: usize) -> PyResult<Val> {
    if depth > MAX_DEPTH {
        return Err(PyRecursionError::new_err("maximum recursion depth exceeded while encoding a JSON object"));
    }
    if v.is_none() {
        return Ok(Val::Null);
    }
    if let Ok(b) = v.cast::<PyBool>() {
        return Ok(Val::Bool(b.is_true()));
    }
    if let Ok(s) = v.cast::<PyString>() {
        return Ok(Val::Str(pstr(s)?));
    }
    if v.cast::<PyInt>().is_ok() {
        if let Ok(i) = v.extract::<i64>() {
            return Ok(Val::Int(i));
        }
        let t = v.py().get_type::<PyInt>().call_method1("__repr__", (v,))?; // (int.__repr__, as json writes it)
        return Ok(Val::Big(t.cast::<PyString>()?.to_str()?.to_string()));
    }
    if let Ok(f) = v.cast::<PyFloat>() {
        return Ok(Val::Float(f.value()));
    }
    if let Ok(l) = v.cast::<PyList>() {
        return Ok(Val::List(l.iter().map(|x| to_val(&x, depth + 1)).collect::<PyResult<_>>()?));
    }
    if let Ok(t) = v.cast::<PyTuple>() {
        return Ok(Val::List(t.iter().map(|x| to_val(&x, depth + 1)).collect::<PyResult<_>>()?));
    }
    if let Ok(d) = v.cast::<PyDict>() {
        let items: Vec<(Bound<'_, PyAny>, Bound<'_, PyAny>)> = if v.is_exact_instance_of::<PyDict>() {
            d.iter().collect()
        } else {
            v.call_method0("items")?.try_iter()?.map(|kv| kv?.extract()).collect::<PyResult<_>>()?
        };
        let mut out = Vec::with_capacity(items.len());
        for (k, x) in items {
            match k.cast::<PyString>() {
                Ok(s) => out.push((pstr(s)?, to_val(&x, depth + 1)?)),
                Err(_) => return Ok(Val::BadKey(type_of(&k))),
            }
        }
        return Ok(Val::Dict(out));
    }
    Ok(Val::Unsupported(type_of(v)))
}

fn seq(v: &Bound<'_, PyAny>) -> PyResult<Vec<Val>> {
    v.try_iter()?.map(|x| to_val(&x?, 1)).collect()
}

/// decisions.canonical(v): json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
/// as ASCII bytes.
#[pyfunction]
pub fn dec_canonical<'py>(py: Python<'py>, v: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
    let out = core::canonical(&to_val(v, 0)?).map_err(err)?;
    Ok(PyBytes::new(py, &out))
}

/// decisions.ring(cell, r).
#[pyfunction]
pub fn dec_ring(cell: (i64, i64, i64), r: i64) -> PyResult<Vec<(i64, i64, i64)>> {
    core::ring(cell.0, cell.1, cell.2, r).map_err(err)
}

/// decisions.dep_digest(slices) ([(cell, slice digest)]): hex hex digits.
#[pyfunction]
pub fn dec_dep_digest(slices: Vec<((i64, i64, i64), String)>, hex: usize) -> PyResult<String> {
    core::dep_digest(slices, hex).map_err(err)
}

/// A shard's node index (decisions._node_index): built once per shard at the asking cell's zoom.
#[pyclass(frozen, module = "earthfast")]
pub struct DecNodeIndex {
    nodes: Vec<Py<PyAny>>,
    index: NodeIndex,
}

/// The node index of a shard's nodes at zoom z (raises as decisions._nodes_near did: OverflowError / ValueError
/// for a coordinate int() refuses; a node it cannot read is left out).
#[pyfunction]
pub fn dec_node_index(nodes: &Bound<'_, PyAny>, z: i64) -> PyResult<DecNodeIndex> {
    let objs: Vec<Bound<'_, PyAny>> = nodes.try_iter()?.collect::<PyResult<_>>()?;
    let vals: Vec<Val> = objs.iter().map(|x| to_val(x, 1)).collect::<PyResult<_>>()?;
    let index = NodeIndex::build(&vals, z).map_err(err)?;
    Ok(DecNodeIndex { nodes: objs.into_iter().map(|x| x.unbind()).collect(), index })
}

/// One shard's slice of a cell (decisions._shard_reads' lookups: ids, the ways' tags or None, [(column, values)] or
/// None, the shard's nodes, their DecNodeIndex or None), made at once as the Python made it (before the next shard).
#[pyclass(frozen, module = "earthfast")]
pub struct DecSlice {
    v: Val,
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn dec_shard_slice(py: Python<'_>, cell: (i64, i64, i64), ids: &Bound<'_, PyAny>, found: &Bound<'_, PyAny>,
                       rules: &Bound<'_, PyAny>, nodes: &Bound<'_, PyAny>, index: &Bound<'_, PyAny>,
                       lifecycle_on: bool, lifecycle_tags: Vec<String>) -> PyResult<DecSlice> {
    let rules = if rules.is_none() {
        None
    } else {
        let mut out = Vec::new();
        for cv in rules.try_iter()? {
            let (c, vals): (Bound<PyString>, Bound<PyAny>) = cv?.extract()?;
            out.push((pstr(&c)?, seq(&vals)?));
        }
        Some(out)
    };
    let nodes = if index.is_none() {
        seq(nodes)?
    } else {
        let ix = index.cast::<DecNodeIndex>()?.get();
        ix.index.of(cell).iter().map(|&k| to_val(ix.nodes[k].bind(py), 1)).collect::<PyResult<_>>()?
    };
    let r = ShardReads { ids: seq(ids)?, found: seq(found)?, rules, nodes };
    Ok(DecSlice { v: core::shard_slice(r, cell, lifecycle_on, &lifecycle_tags).map_err(err)? })
}

/// decisions.slice_digest's digest of its parts ([(name, value)] in its order: "dedecks" the build's name,
/// "osmtags" the digest, "rails" / "lanes" a DecSlice; None: "off").
#[pyfunction]
pub fn dec_slice_digest(parts: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut ps = Vec::new();
    for item in parts.try_iter()? {
        let (name, v): (String, Bound<PyAny>) = item?.extract()?;
        let v = if v.is_none() {
            None
        } else if let Ok(sl) = v.cast::<DecSlice>() {
            Some(sl.get().v.clone())
        } else {
            Some(to_val(&v, 1)?)
        };
        ps.push((name, v));
    }
    core::slice_digest(ps).map_err(err)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dec_canonical, m)?)?;
    m.add_function(wrap_pyfunction!(dec_ring, m)?)?;
    m.add_function(wrap_pyfunction!(dec_dep_digest, m)?)?;
    m.add_function(wrap_pyfunction!(dec_node_index, m)?)?;
    m.add_function(wrap_pyfunction!(dec_slice_digest, m)?)?;
    m.add_function(wrap_pyfunction!(dec_shard_slice, m)?)?;
    m.add_class::<DecNodeIndex>()?;
    m.add_class::<DecSlice>()?;
    Ok(())
}
