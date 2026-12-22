//! The decision archives' digests for server/decisions.py (tq567): Python values into decslice_core's `Val` (as
//! json's C encoder reads them: None, True / False, str, int, float, list / tuple, dict; subclasses by their base's
//! data), the node index as a Python object (decisions keeps one per shard, the last 8 made: FIFO), and the dec_*
//! functions. decisions.SLICE_NATIVE names the module version they need (fast.require).
//!
//! What the Python read, and in its order (Codex diff review r1): a node's coordinates are read with Python's own
//! nd[1] / nd[2] / float() / `<=` (its exceptions, KeyError of a dict node and float("１２") included); a node's
//! payload is converted only when the node is kept; a conversion never raises for JSON data (too deep, an int
//! too long for its text: `Val::Raise`, raised where the encoder meets it, in sorted-key order).
use pyo3::exceptions::{PyIndexError, PyOverflowError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use std::collections::BTreeMap;

use crate::decslice_core::{self as core, NodeIndex, PStr, Part, ShardReads, Val, E, MAX_DEPTH};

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

/// v as json's encoder sees it (in its order of checks). Its errors are values (`Val::Raise`, raised by the encoder
/// where it meets them); a PyErr only from Python itself on data that is not JSON's (a dict subclass's items()).
pub fn to_val(v: &Bound<'_, PyAny>, depth: usize) -> PyResult<Val> {
    if depth > MAX_DEPTH {
        return Ok(Val::Raise(E::Recursion("maximum recursion depth exceeded while encoding a JSON object".into())));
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
        // (int.__repr__, as json writes it; past sys.set_int_max_str_digits it raises ValueError)
        return match v.py().get_type::<PyInt>().call_method1("__repr__", (v,)) {
            Ok(t) => Ok(Val::Big(t.cast::<PyString>()?.to_str()?.to_string())),
            Err(e) if e.is_instance_of::<PyValueError>(v.py()) => Ok(Val::Raise(E::Value(e.to_string()))),
            Err(e) => Err(e),
        };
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

/// Python's float(x) (an exact float as it is, anything else through float itself: "１２", " 5 ", "1_0", "nan").
fn py_float(x: &Bound<'_, PyAny>) -> PyResult<f64> {
    if let Ok(f) = x.cast_exact::<PyFloat>() {
        return Ok(f.value());
    }
    x.py().get_type::<PyFloat>().call1((x,))?.extract()
}

/// The node index of a shard's nodes at zoom z, as decisions._nodes_near made it: per node in order,
/// `lo, la = float(nd[1]), float(nd[2])` with Python's own [] and float(), a node raising TypeError / ValueError /
/// IndexError (or a subclass) skipped, any other error (KeyError of a dict node, OverflowError of a huge int)
/// raised; then int() of the cell maths (ValueError for nan, OverflowError for inf: outside the try).
#[pyfunction]
pub fn dec_node_index(nodes: &Bound<'_, PyAny>, z: i64) -> PyResult<DecNodeIndex> {
    let py = nodes.py();
    let mut index = NodeIndex::new(z).map_err(err)?;
    let mut objs: Vec<Py<PyAny>> = Vec::new();
    for nd in nodes.try_iter()? {
        let nd = nd?;
        let got = (|| -> PyResult<(f64, f64)> { Ok((py_float(&nd.get_item(1)?)?, py_float(&nd.get_item(2)?)?)) })();
        match got {
            Ok((lo, la)) => index.add(objs.len(), lo, la).map_err(err)?,
            Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyIndexError>(py) => {}
            Err(e) => return Err(e),
        }
        objs.push(nd.unbind());
    }
    Ok(DecNodeIndex { nodes: objs, index })
}

/// The candidates kept by decisions._shard_slice's filter, `lon0 - pad <= nd[1] <= lon1 + pad and lat0 - pad <= nd[2]
/// <= lat1 + pad` (Python's [] and `<=`, chained and short-circuited as Python's), each as list(nd); every candidate
/// is tested before any is converted (the Python's list comprehension, then its sort keys).
fn kept_nodes<'py>(py: Python<'py>, cell: (i64, i64, i64), cands: impl Iterator<Item = PyResult<Bound<'py, PyAny>>>)
                   -> PyResult<Vec<Val>> {
    let (x0, x1, y0, y1) = core::pad_bounds(cell);
    let (x0, x1, y0, y1) = (PyFloat::new(py, x0), PyFloat::new(py, x1), PyFloat::new(py, y0), PyFloat::new(py, y1));
    let mut kept = Vec::new();
    for nd in cands {
        let nd = nd?;
        let lo = nd.get_item(1)?;
        if !(x0.le(&lo)? && lo.le(&x1)?) {
            continue;
        }
        let la = nd.get_item(2)?;
        if y0.le(&la)? && la.le(&y1)? {
            kept.push(py.get_type::<PyList>().call1((nd,))?); // list(nd)
        }
    }
    kept.iter().map(|l| to_val(l, 1)).collect()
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
        kept_nodes(nodes.py(), cell, nodes.try_iter()?)?
    } else {
        let ix = index.cast::<DecNodeIndex>()?.get();
        kept_nodes(py, cell, ix.index.of(cell).iter().map(|&k| PyResult::Ok(ix.nodes[k].bind(py).clone())))?
    };
    let r = ShardReads { ids: seq(ids)?, found: seq(found)?, rules, nodes };
    Ok(DecSlice { v: core::shard_slice(r, lifecycle_on, &lifecycle_tags).map_err(err)? })
}

/// decisions.slice_digest's digest of its parts ([(name, value)] in its order: "dedecks" the build's name,
/// "osmtags" the digest, "rails" / "lanes" a DecSlice; None: "off"). joinfree (slice rule 2, a cell without ways:
/// tq557): "rails" / "lanes" are True (source on: "noways") or None ("off"), a DecSlice there raises ValueError;
/// without joinfree True there raises ValueError.
#[pyfunction]
#[pyo3(signature = (parts, joinfree=false))]
pub fn dec_slice_digest(parts: &Bound<'_, PyAny>, joinfree: bool) -> PyResult<String> {
    let mut ps = Vec::new();
    for item in parts.try_iter()? {
        let (name, v): (String, Bound<PyAny>) = item?.extract()?;
        let v = if v.is_none() {
            Part::Off
        } else if v.cast::<PyBool>().is_ok_and(|b| b.is_true()) {
            Part::NoWays
        } else if let Ok(sl) = v.cast::<DecSlice>() {
            Part::Slice(sl.get().v.clone())
        } else {
            Part::Val(to_val(&v, 1)?)
        };
        ps.push((name, v));
    }
    core::slice_parts(ps, joinfree).map_err(err)
}

/// A cell's `w/` record (tq557): None when not trusted; else its way ids (str, the caller's order) as
/// json.dumps(ids, separators=(",", ":")), or, no ids, b'{"noways":true}' when both row counts are 0 and b"[]" when
/// not. A way id that is not a str: TypeError.
#[pyfunction]
pub fn dec_ways_record<'py>(py: Python<'py>, trusted: bool, ids: &Bound<'py, PyAny>, rail_rows: u64, road_rows: u64)
                            -> PyResult<Option<Bound<'py, PyBytes>>> {
    if !trusted {
        return Ok(None);
    }
    let mut v = Vec::new();
    for i in ids.try_iter()? {
        let i = i?;
        match i.cast::<PyString>() {
            Ok(s) => v.push(pstr(s)?),
            Err(_) => return Err(PyTypeError::new_err(format!("a way id is a str, not {}", type_of(&i)))),
        }
    }
    Ok(core::ways_record(true, &v, rail_rows, road_rows).map(|b| PyBytes::new(py, &b)))
}

/// A `w/` record's (ids, marker): ([], True) for the marker, (ids, False) for a list in ways_record's own bytes;
/// anything else ValueError.
#[pyfunction]
pub fn dec_ways_parse<'py>(py: Python<'py>, b: &[u8]) -> PyResult<(Vec<Bound<'py, PyAny>>, bool)> {
    let (ids, marker) = core::ways_parse(b).map_err(err)?;
    let mut out = Vec::with_capacity(ids.len());
    for s in ids {
        out.push(match s {
            PStr::U(t) => PyString::new(py, &t).into_any(),
            PStr::Cp(cps) => {
                let raw: Vec<u8> = cps.iter().flat_map(|c| c.to_le_bytes()).collect();
                PyBytes::new(py, &raw).call_method1("decode", ("utf-32-le", "surrogatepass"))?
            }
        });
    }
    Ok((out, marker))
}

/// The three-way merge of one block (tq557, PLAN-v6 §5.1; decslice_core::merge): base / parent / job keys, each
/// {full key: payload sha256}, and the plans' and facts' rings. Returns sorted lists (take_job, keep_parent,
/// superseded, retired). A key that is not a decision key: ValueError.
#[pyfunction]
pub fn dec_merge(base_keys: BTreeMap<String, String>, parent_keys: BTreeMap<String, String>,
                 job_keys: BTreeMap<String, String>, ring_plans: i64, ring_facts: i64)
                 -> PyResult<(Vec<String>, Vec<String>, Vec<String>, Vec<String>)> {
    let m = core::merge(&base_keys, &parent_keys, &job_keys, ring_plans, ring_facts).map_err(err)?;
    Ok((m.take_job, m.keep_parent, m.superseded, m.retired))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dec_canonical, m)?)?;
    m.add_function(wrap_pyfunction!(dec_ring, m)?)?;
    m.add_function(wrap_pyfunction!(dec_dep_digest, m)?)?;
    m.add_function(wrap_pyfunction!(dec_node_index, m)?)?;
    m.add_function(wrap_pyfunction!(dec_slice_digest, m)?)?;
    m.add_function(wrap_pyfunction!(dec_shard_slice, m)?)?;
    m.add_function(wrap_pyfunction!(dec_ways_record, m)?)?;
    m.add_function(wrap_pyfunction!(dec_ways_parse, m)?)?;
    m.add_function(wrap_pyfunction!(dec_merge, m)?)?;
    m.add("DEC_SLICE_RULE", core::DEC_SLICE_RULE)?;  // (tq557: decisions.vkey_doc's "slice_rule")
    m.add_class::<DecNodeIndex>()?;
    m.add_class::<DecSlice>()?;
    Ok(())
}
