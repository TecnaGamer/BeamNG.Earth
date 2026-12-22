//! The road sections on the ground, on individual bridge decks, and in tunnels.
//! Feed the same pieces to the cutters and the cross-cell key calculation.
mod core;

use super::{arc_of, cut, degenerate, to_py, Ring, NP_BUFSIZE};
use crate::dm::Dm;
use crate::levelrules::ground_pieces;
use crate::levels::{level_rule, level_spans, np_sum};
use core::{KeyError, Span};
use numpy::{PyArray2, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Obj<'py> = Bound<'py, PyAny>;

fn rings<'py>(feats: &Obj<'py>, i: &Obj<'py>) -> PyResult<Vec<Obj<'py>>> {
    let mut out = Vec::new();
    for part in feats
        .call_method1(intern!(feats.py(), "parts"), (i,))?
        .try_iter()?
    {
        for ring in part?.try_iter()? {
            let ring = ring?;
            if ring.len()? >= 2 {
                out.push(ring);
            }
        }
    }
    Ok(out)
}

fn as_ring<'py>(ring: &Obj<'py>) -> PyResult<PyReadonlyArray2<'py, f64>> {
    if ring.is_exact_instance_of::<PyArray2<f64>>() {
        ring.extract()
    } else {
        ring.py()
            .import("numpy")?
            .call_method1("asarray", (ring, "float64"))?
            .extract()
    }
}

#[pyfunction]
fn road_feature_length<'py>(feats: &Obj<'py>, i: &Obj<'py>) -> PyResult<f64> {
    let mut total = 0.;
    let mut col = Vec::new();
    for obj in rings(feats, i)? {
        let arr = as_ring(&obj)?;
        if arr.shape()[1] < 2 {
            return Err(pyo3::exceptions::PyIndexError::new_err(format!(
                "index 1 is out of bounds for axis 1 with size {}",
                arr.shape()[1]
            )));
        }
        let ring = Ring::of(&arr)?;
        ring.col(1, &mut col);
        let sum = if ring.lat_buffered() {
            col.chunks(NP_BUFSIZE).map(np_sum).fold(0., |a, b| a + b)
        } else {
            np_sum(&col)
        };
        let cos = (sum / ring.k as f64).to_radians().dcos();
        // Reuse the latitude allocation for segment lengths. np.sum performs
        // pairwise reduction, unlike the cut path's sequential cumulative arc.
        col.clear();
        col.extend((1..ring.k).map(|j| {
            let dx = ring.at(j, 0) - ring.at(j - 1, 0);
            let dy = ring.at(j, 1) - ring.at(j - 1, 1);
            (dx * cos).dhypot(dy)
        }));
        total += np_sum(&col) * 111320.;
    }
    Ok(total)
}

fn triple<'py>(row: Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
    let fields = if row.is_exact_instance_of::<PyTuple>() {
        row.cast_into::<PyTuple>()?
    } else {
        row.py()
            .get_type::<PyTuple>()
            .call1((row,))?
            .cast_into::<PyTuple>()?
    };
    match fields.len() {
        3 => Ok(fields),
        n if n < 3 => Err(PyValueError::new_err(format!(
            "not enough values to unpack (expected 3, got {n})"
        ))),
        _ => Err(PyValueError::new_err(
            "too many values to unpack (expected 3)",
        )),
    }
}

fn filtered(ranges: &Obj<'_>, want: &str, min_part: Option<f64>) -> PyResult<Vec<Span>> {
    let mut out = Vec::new();
    for row in ranges.try_iter()? {
        let row = triple(row?)?;
        if row.get_item(2)?.eq(want)? {
            let a: f64 = row.get_item(0)?.extract()?;
            let b: f64 = row.get_item(1)?.extract()?;
            if min_part.is_none_or(|min| b - a > min) {
                out.push((a, b));
            }
        }
    }
    Ok(out)
}

#[pyfunction]
fn road_ground_ranges(ranges: &Obj<'_>, min_part: f64) -> PyResult<Vec<Span>> {
    let mut rows = Vec::new();
    for row in ranges.try_iter()? {
        let row = triple(row?)?;
        rows.push((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?, 0));
    }
    Ok(ground_pieces(&rows, min_part))
}

/// Keep the per-layer Python memo (also read by bridge_levels) and pass the
/// mapped rows directly to the same Rust solver as bridge_level_spans.
fn bridge_spans<'py>(
    feats: &Obj<'py>,
    i: &Obj<'py>,
    ranges: &Obj<'py>,
    min_part: f64,
) -> PyResult<Bound<'py, PyList>> {
    let py = feats.py();
    let intervals = filtered(ranges, "bridge", None)?;
    if intervals.is_empty() {
        return Ok(PyList::empty(py));
    }
    let attrs = feats.getattr("__dict__")?;
    let memo = attrs.call_method1("setdefault", ("_bridge_level_spans", PyDict::new(py)))?;
    let mut rows = Vec::new();
    for row in ranges.try_iter()? {
        let row = triple(row?)?;
        rows.push(row);
    }
    let key = (i, PyTuple::new(py, rows)?).into_pyobject(py)?;
    if let Some(cached) = memo.cast::<PyDict>()?.get_item(&key)? {
        return Ok(cached.cast_into::<PyList>()?);
    }
    let table = feats.getattr("rules")?.call_method1("get", ("level",))?;
    let mut rules = Vec::new();
    if !table.is_none() && !table.getattr("feature")?.is_empty()? {
        let starts = table.getattr("start")?;
        let ends = table.getattr("end")?;
        let values = table.getattr("value")?;
        for j in table.call_method1("rows", (i,))?.try_iter()? {
            let j = j?;
            let (a, b) = (
                starts.get_item(&j)?.extract()?,
                ends.get_item(&j)?.extract()?,
            );
            if let Some(rule) = level_rule(a, b, values.get_item(&j)?.str()?.to_str()?) {
                rules.push(rule);
            }
        }
    }
    let spans = PyList::new(py, level_spans(&intervals, &rules, min_part))?;
    memo.set_item(key, &spans)?;
    Ok(spans)
}

#[pyfunction]
fn road_bridge_spans<'py>(
    feats: &Obj<'py>,
    i: &Obj<'py>,
    ranges: &Obj<'py>,
    min_part: f64,
    levels_only: bool,
) -> PyResult<Bound<'py, PyList>> {
    let spans = bridge_spans(feats, i, ranges, min_part)?;
    if !levels_only {
        return Ok(spans);
    }
    let values = spans
        .iter()
        .map(|row| row.get_item(2))
        .collect::<PyResult<Vec<_>>>()?;
    let count = rings(feats, i)?.len();
    let out = PyList::empty(feats.py());
    for _ in 0..count {
        for level in &values {
            out.append(level)?;
        }
    }
    Ok(out)
}

#[pyfunction(signature=(feats,i,want,ranges,min_part,keys=None))]
fn road_level_parts<'py>(
    feats: &Obj<'py>,
    i: &Obj<'py>,
    want: &str,
    ranges: &Obj<'py>,
    min_part: f64,
    keys: Option<(Obj<'py>, i64, i64, i64)>,
) -> PyResult<Bound<'py, PyList>> {
    let py = feats.py();
    // Most requests are whole ground rings with no level facts. Return
    // them directly, without temporary span, ring or coordinate buffers.
    if keys.is_none()
        && want == "ground"
        && min_part < 1.
        && ranges.cast::<PyList>().is_ok_and(|r| r.is_empty())
    {
        let out = PyList::empty(py);
        for part in feats.call_method1(intern!(py, "parts"), (i,))?.try_iter()? {
            for ring in part?.try_iter()? {
                let ring = ring?;
                if ring.len()? >= 2 {
                    out.append(ring)?;
                }
            }
        }
        return Ok(out);
    }
    let pieces = match want {
        "ground" => road_ground_ranges(ranges, min_part)?,
        "bridge" => bridge_spans(feats, i, ranges, min_part)?
            .iter()
            .map(|row| Ok((row.get_item(0)?.extract()?, row.get_item(1)?.extract()?)))
            .collect::<PyResult<_>>()?,
        _ => filtered(ranges, want, Some(min_part))?,
    };
    let ids = if let Some((raw, own, sub, stride)) = keys {
        let mapped = if want == "ground" {
            road_ground_ranges(&raw, min_part)?
        } else {
            filtered(&raw, want, None)?
        };
        let ids = core::keys(&pieces, &mapped, own, sub).map_err(|err| match err {
            KeyError::Nan => PyValueError::new_err("cannot convert float NaN to integer"),
            KeyError::Overflow => {
                PyOverflowError::new_err("cannot convert float infinity to integer")
            }
        })?;
        Some((ids, stride))
    } else {
        None
    };
    let out = PyList::empty(py);
    let whole = |(a, b): Span| a == 0.0 && b == 1.0;
    let cut_needed = pieces.iter().any(|&p| !whole(p));
    let mut col = Vec::new();
    for (r, obj) in rings(feats, i)?.into_iter().enumerate() {
        // A whole piece is the caller's original Python object, even when
        // its line has no length or is not a float64 array.
        let input = if cut_needed {
            Some(as_ring(&obj)?)
        } else {
            None
        };
        let ring = input.as_ref().map(Ring::of).transpose()?;
        let mut arc = Vec::new();
        let mut empty_cut = false;
        if let Some(ring) = &ring {
            // Different endpoint latitudes guarantee a nonzero arc. A key
            // only needs that fact. Horizontal and closed lines use the
            // ordinary arc test, as do all actual cuts.
            if ids.is_none() || ring.k < 2 || ring.at(0, 1) == ring.at(ring.k - 1, 1) {
                arc = arc_of(ring, &mut col);
                empty_cut = degenerate(ring.k, &arc);
            }
        }
        for (j, &piece) in pieces.iter().enumerate() {
            // A nondegenerate cut always has two endpoints. No need to count
            // every inner vertex just to decide whether to emit the key.
            if !whole(piece) && empty_cut {
                continue;
            }
            if let Some((keys, stride)) = &ids {
                let key = keys[j]
                    .checked_add(*stride as i128 * r as i128)
                    .ok_or_else(|| PyOverflowError::new_err("part key overflow"))?;
                out.append(key)?;
            } else if whole(piece) {
                out.append(&obj)?;
            } else if let Some(ring) = &ring {
                let (v, n) = cut(ring, &arc, piece.0, piece.1, &mut col);
                out.append(to_py(py, v, n, ring.d)?)?;
            }
        }
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ROAD_INTERVALS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(road_feature_length, m)?)?;
    m.add_function(wrap_pyfunction!(road_ground_ranges, m)?)?;
    m.add_function(wrap_pyfunction!(road_bridge_spans, m)?)?;
    m.add_function(wrap_pyfunction!(road_level_parts, m)?)
}
