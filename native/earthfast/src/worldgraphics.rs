//! Apply live display changes in the original tracker and notification order.
mod core;
use pyo3::{
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt},
};

type Obj<'a> = Bound<'a, PyAny>;

fn number(msg: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<f64>> {
    let Some(v) = msg.get_item(key)? else {
        return Ok(None);
    };
    if v.is_instance_of::<PyBool>()
        || !(v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>())
    {
        return Ok(None);
    }
    v.extract().map(Some)
}
fn attr(target: &Obj<'_>, name: &str) -> PyResult<f64> {
    target.getattr(name)?.extract()
}
fn distances(tr: &Obj<'_>, send: f64, extra: f64) -> PyResult<()> {
    tr.setattr("send_m", send)?;
    tr.setattr("drop_m", send + extra)
}
fn inner(conn: &Obj<'_>, sky: &Obj<'_>, bld: &Obj<'_>) -> PyResult<()> {
    let py = conn.py();
    sky.setattr(
        pyo3::intern!(py, "inner"),
        (
            conn.call_method0(pyo3::intern!(conn.py(), "far_reach"))?,
            bld.getattr(pyo3::intern!(conn.py(), "SKY_UNIT"))?,
        ),
    )
}

#[pyfunction]
fn world_graphics(
    conn: &Obj<'_>,
    msg: &Bound<'_, PyDict>,
    trees: &Obj<'_>,
    bld: &Obj<'_>,
    bounds: (f64, f64),
    max_pixels: f64,
    min_view: f64,
) -> PyResult<bool> {
    let current = [
        attr(conn, "lod_scale")?,
        attr(conn, "tree_scale")?,
        attr(conn, "building_scale")?,
    ];
    let values = [
        number(msg, "lodScale")?,
        number(msg, "treeScale")?,
        number(msg, "buildingScale")?,
        number(msg, "lodPx")?,
        number(msg, "viewM")?,
    ];
    let choice = core::resolve(current, values, bounds, max_pixels, min_view);
    let [lod, tree, scale] = choice.scales;
    let mut far = lod != current[0];
    conn.setattr("lod_scale", lod)?;
    if tree != current[1] {
        conn.setattr("tree_scale", tree)?;
        let send = attr(trees, "SEND_M")?;
        distances(
            &conn.getattr(pyo3::intern!(conn.py(), "veg"))?,
            tree * send,
            attr(trees, "DROP_M")? - send,
        )?;
    }
    if scale != current[2] {
        conn.setattr("building_scale", scale)?;
        conn.call_method1(
            pyo3::intern!(conn.py(), "set_far_reach"),
            (bld.getattr(pyo3::intern!(conn.py(), "FAR_SEND_M"))?
                .extract::<f64>()?
                * scale,),
        )?;
        let sky = conn.getattr(pyo3::intern!(conn.py(), "bldsky"))?;
        if !sky.is_none() {
            let send = bld
                .getattr(pyo3::intern!(conn.py(), "SKY_SEND_M"))?
                .extract::<f64>()?;
            distances(
                &sky,
                send * scale,
                bld.getattr(pyo3::intern!(conn.py(), "SKY_DROP_M"))?
                    .extract::<f64>()?
                    - send,
            )?;
            inner(conn, &sky, bld)?;
        }
        conn.call_method0(pyo3::intern!(conn.py(), "set_hz_reach"))?;
        let bridges = conn.getattr(pyo3::intern!(conn.py(), "brfar"))?;
        if !bridges.is_none() {
            let send = bld
                .getattr(pyo3::intern!(conn.py(), "BRIDGE_FAR_SEND_M"))?
                .extract::<f64>()?;
            distances(
                &bridges,
                send * scale,
                bld.getattr(pyo3::intern!(conn.py(), "BRIDGE_FAR_DROP_M"))?
                    .extract::<f64>()?
                    - send,
            )?;
        }
    }
    if let Some(photo) = msg.get_item("photoPx")?.filter(|p| !p.is_none()) {
        conn.getattr(pyo3::intern!(conn.py(), "s"))?
            .call_method1("set_base_px", (photo,))?;
    }
    if let Some(v) = choice.pixels {
        far = far
            || conn
                .call_method0(pyo3::intern!(conn.py(), "lod_px_now"))?
                .ne(v)?;
        conn.setattr("lod_px", v)?;
    }
    if let Some(cap) = choice.view {
        far = far
            || conn
                .getattr(pyo3::intern!(conn.py(), "view_cap"))?
                .ne(cap)?;
        conn.setattr("view_cap", cap)?;
        conn.call_method0(pyo3::intern!(conn.py(), "set_hz_reach"))?;
    }
    Ok(far)
}

#[pyfunction]
pub(crate) fn world_building_reach(conn: &Obj<'_>) -> PyResult<()> {
    let py = conn.py();
    let (bld, far_factor, far_cap, sky_factor, sky_cap): (Obj<'_>, f64, f64, f64, f64) = conn
        .getattr(pyo3::intern!(py, "_building_config"))?
        .extract()?;
    let bld = &bld;
    let scale = match conn.getattr(pyo3::intern!(conn.py(), "building_scale")) {
        Ok(v) if v.is_truthy()? => v.extract()?,
        Ok(_) => 1.,
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(conn.py()) => 1.,
        Err(e) => return Err(e),
    };
    let eye = if conn
        .getattr(pyo3::intern!(conn.py(), "map_view"))?
        .is_truthy()?
        || conn
            .getattr(pyo3::intern!(conn.py(), "map_open"))?
            .is_truthy()?
    {
        Some(
            conn.call_method0(pyo3::intern!(conn.py(), "eye_clearance"))?
                .extract()?,
        )
    } else {
        None
    };
    let far = core::reach(
        scale,
        bld.getattr(pyo3::intern!(conn.py(), "FAR_SEND_M"))?
            .extract::<f64>()?,
        eye,
        far_factor,
        far_cap,
    );
    if (conn
        .call_method0(pyo3::intern!(conn.py(), "far_reach"))?
        .extract::<f64>()?
        - far)
        .abs()
        > 50.
    {
        conn.call_method1(pyo3::intern!(conn.py(), "set_far_reach"), (far,))?;
    }
    let sky = conn.getattr(pyo3::intern!(conn.py(), "bldsky"))?;
    if !sky.is_none() {
        let base = bld
            .getattr(pyo3::intern!(conn.py(), "SKY_SEND_M"))?
            .extract::<f64>()?;
        let send = core::reach(scale, base, eye, sky_factor, sky_cap);
        if (sky
            .getattr(pyo3::intern!(conn.py(), "send_m"))?
            .extract::<f64>()?
            - send)
            .abs()
            > 50.
        {
            distances(
                &sky,
                send,
                bld.getattr(pyo3::intern!(conn.py(), "SKY_DROP_M"))?
                    .extract::<f64>()?
                    - base,
            )?;
        }
        inner(conn, &sky, bld)?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORLD_GRAPHICS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(world_graphics, m)?)?;
    m.add_function(wrap_pyfunction!(world_building_reach, m)?)
}
