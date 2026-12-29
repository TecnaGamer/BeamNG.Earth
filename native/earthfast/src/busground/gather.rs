//! The rings a Keepout is made of: the bus stations' yards, platforms and roofs, the railway stations' platforms
//! and roofs. cls: busstationkeep.Keepout. (The stations near a tile are Python's: finding them waits for map cells.)
use super::*;

/// Has the ring three corners? (len(r) >= 3)
fn long(r: &Obj<'_>) -> PyResult<bool> {
    Ok(r.len()? >= 3)
}

fn station_rings<'py>(st: &Obj<'py>, out: &mut Vec<Obj<'py>>) -> PyResult<()> {
    let py = st.py();
    let bm = bm(py)?;
    let yard = py.import(intern!(py, "busyard"))?;
    if !st.call_method0(intern!(py, "confident"))?.is_truthy()? {
        return Ok(());
    }
    for r in yard
        .call_method1(intern!(py, "yard_polys"), (st,))?
        .try_iter()?
    {
        out.push(as_float(&r?)?);
    }
    for r in bm
        .call_method1(intern!(py, "_platform_rings"), (st,))?
        .try_iter()?
    {
        out.push(r?);
    }
    for c in st.getattr(intern!(py, "canopies"))?.try_iter()? {
        let r = c?.get_item(intern!(py, "ring"))?;
        if long(&r)? {
            out.push(bm.call_method1(intern!(py, "_ccw"), (r,))?);
        }
    }
    Ok(())
}

fn rail_rings<'py>(st: &Obj<'py>, out: &mut Vec<Obj<'py>>) -> PyResult<()> {
    let py = st.py();
    for p in st.getattr(intern!(py, "platforms"))?.try_iter()? {
        let r = p?.getattr(intern!(py, "ring"))?;
        if long(&r)? {
            out.push(as_float(&r)?);
        }
    }
    for item in st.getattr(intern!(py, "roofs"))?.try_iter()? {
        let (_, r) = two(&item?)?;
        if long(&r)? {
            out.push(as_float(&r)?);
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bus_keep_stations<'py>(cls: &Obj<'py>, stations: &Obj<'py>) -> PyResult<Obj<'py>> {
    let mut rings = Vec::new();
    for st in stations.try_iter()? {
        station_rings(&st?, &mut rings)?;
    }
    cls.call1((PyList::new(cls.py(), rings)?,))
}

#[pyfunction]
pub(super) fn bus_keep_rail_stations<'py>(
    cls: &Obj<'py>,
    stations: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let mut rings = Vec::new();
    for st in stations.try_iter()? {
        rail_rings(&st?, &mut rings)?;
    }
    cls.call1((PyList::new(cls.py(), rings)?,))
}
