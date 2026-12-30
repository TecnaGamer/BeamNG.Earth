//! Host adapter. Retirement decisions precede file operations and run on
//! the session thread. The timer stays owned by the asynchronous connection.
use crate::pruning;
use pyo3::{prelude::*, types::PyDict};
use std::collections::{BTreeMap, BTreeSet};
type Ids = BTreeSet<u64>;

#[pyfunction]
fn anchor_schedule(s: &Bound<'_, PyAny>, cutoff: u64) -> PyResult<bool> {
    let scheduled = s.getattr("_prune_scheduled")?;
    let ready = s.getattr("_prune_ready")?;
    // A repeated far_done must not walk all anchors or prepare pins.
    if scheduled.contains(cutoff)? || ready.contains(cutoff)? {
        return Ok(false);
    }
    let known = s.call_method0("_known_anchor_ids")?.extract::<Ids>()?;
    Ok(pruning::has_older(cutoff, &known))
}

/// A pose can report an unknown integral ID of either sign. Saturation
/// preserves its order relative to the server's positive issued IDs.
fn held_ids(held: &Bound<'_, PyAny>) -> PyResult<Ids> {
    let mut ids = Ids::new();
    for v in held.try_iter()? {
        let v = v?;
        ids.insert(match v.extract::<u64>() {
            Ok(n) => n,
            Err(_) if v.lt(0i32)? => 0,
            Err(_) => u64::MAX,
        });
    }
    Ok(ids)
}

/// The cutoff to prune now, if any, and the ready cutoffs left after it.
/// The caller prunes: that lists folders and must not run under this frame.
#[pyfunction]
fn anchor_cutoff(mut ready: Ids, held: &Bound<'_, PyAny>) -> PyResult<(Option<u64>, Ids)> {
    let cutoff = pruning::take_ready(&mut ready, &held_ids(held)?);
    Ok((cutoff, ready))
}

/// The ready cutoffs worth keeping, after the prune: a busy anchor can
/// requeue its own cutoff there.
#[pyfunction]
fn anchor_compact(mut ready: Ids, held: &Bound<'_, PyAny>, known: Ids) -> PyResult<Ids> {
    pruning::compact(&mut ready, &held_ids(held)?, &known);
    Ok(ready)
}

type Keys<'py> = Vec<Bound<'py, PyAny>>;
type Batch<'py> = (u64, Keys<'py>, Keys<'py>, Keys<'py>);

/// Index only the event-loop-owned maps. Worker-owned sets and game
/// holds must still be checked at the point of release.
#[pyfunction]
fn anchor_retire<'py>(s: &Bound<'py, PyAny>, cutoff: u64) -> PyResult<(Vec<Batch<'py>>, bool)> {
    let mut busy = Ids::new();
    for field in [
        "far_owner",
        "far_deleting",
        "far_waiters",
        "hm_inflight",
        "prov_info",
    ] {
        for key in s.getattr(field)?.try_iter()? {
            busy.insert(key?.get_item(0)?.extract()?);
        }
    }
    let anchors = s.getattr("anchors")?;
    let mut published = Vec::new();
    for (id, anchor) in anchors.cast::<PyDict>()?.iter() {
        let aid = id.extract::<u64>()?;
        published.push(aid);
        if anchor
            .getattr("swap_gate")
            .is_ok_and(|gate| !gate.is_none())
        {
            busy.insert(aid);
        }
    }
    let mut pins = Ids::new();
    for c in s.getattr("connections")?.try_iter()? {
        let c = c?;
        if let Ok(active) = c.getattr("active") {
            if !active.is_none() {
                busy.insert(active.extract()?);
            }
        }
        if let Ok(held) = c.getattr("anchor_pins") {
            for id in held.try_iter()? {
                pins.insert(id?.extract()?);
            }
        }
    }
    let (ids, retry) = pruning::retire(cutoff, published, &pins, &busy);
    let mut batches: Vec<Batch<'py>> = ids
        .into_iter()
        .map(|id| (id, vec![], vec![], vec![]))
        .collect();
    if !batches.is_empty() {
        let index: BTreeMap<_, _> = batches.iter().enumerate().map(|(i, b)| (b.0, i)).collect();
        for (field, kind) in [("tiles", 0), ("lod_errs", 1), ("tex_rev", 2)] {
            for key in s.getattr(field)?.try_iter()? {
                let key = key?;
                let aid = key.get_item(0)?.extract::<u64>()?;
                if let Some(&slot) = index.get(&aid) {
                    let batch = &mut batches[slot];
                    match kind {
                        0 => batch.1.push(key),
                        1 => batch.2.push(key),
                        _ => batch.3.push(key),
                    }
                }
            }
        }
    }
    Ok((batches, retry))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("ANCHOR_RETIRE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(anchor_schedule, m)?)?;
    m.add_function(wrap_pyfunction!(anchor_cutoff, m)?)?;
    m.add_function(wrap_pyfunction!(anchor_compact, m)?)?;
    m.add_function(wrap_pyfunction!(anchor_retire, m)?)?;
    Ok(())
}
