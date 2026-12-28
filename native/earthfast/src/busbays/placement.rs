//! Lane clearance and kerb placement. The station geometry calls are observable,
//! so keep their short circuit order even on cached and invalid stations.
use super::*;

// A bay's corners keep this far off a public street's centreline (m).
const STREET_CLEAR: f64 = 3.2;

pub(super) fn lane_hit<'py>(ctx: &Ctx<'py>, st: &Obj<'py>, bay: &Obj<'py>) -> PyResult<bool> {
    if !st.getattr(intern!(ctx.py, "lanes"))?.is_truthy()? {
        return Ok(false);
    }
    let samples = matrix(ctx.py, &Body::read(bay)?.samples(ctx.py)?);
    ctx.bs
        .call_method1(intern!(ctx.py, "lane_blocked"), (st, samples, -0.2, true))?
        .call_method0(intern!(ctx.py, "any"))?
        .is_truthy()
}

pub(super) fn parallel<'py>(ctx: &Ctx<'py>, st: &Obj<'py>, bay: &Obj<'py>) -> PyResult<bool> {
    let body = Body::read(bay)?;
    let samples = body.samples(ctx.py)?;
    for mouth in st.getattr(intern!(ctx.py, "mouths"))?.try_iter()? {
        let center = point(&mouth?)?;
        let radius: f64 = ctx.bs.getattr(intern!(ctx.py, "MOUTH_R_M"))?.extract()?;
        if samples.iter().any(|&p| norm(sub(p, center)) < radius) {
            return Ok(false);
        }
    }
    let pts = matrix(ctx.py, &samples);
    let path_dist = intern!(ctx.py, "path_dist");
    for lane in st.getattr(intern!(ctx.py, "lanes"))?.try_iter()? {
        let lane = lane?;
        let path = lane.get_item(intern!(ctx.py, "xy"))?;
        let d = ctx.bs.call_method1(path_dist, (&path, &pts))?;
        let limit = lane.get_item(intern!(ctx.py, "core"))?.extract::<f64>()? - 0.2;
        if !d
            .rich_compare(limit, pyo3::basic::CompareOp::Lt)?
            .call_method0(intern!(ctx.py, "any"))?
            .is_truthy()?
        {
            continue;
        }
        if path.len()? == 1 {
            // The reference queries the centre before indexing the missing end.
            ctx.bs.call_method1(
                path_dist,
                (
                    &path,
                    bay.getattr(intern!(ctx.py, "c"))?.get_item(ctx.py.None())?,
                ),
            )?;
            path.get_item(1)?;
        }
        let Some(pts) = as_float(&path).ok().and_then(|a| arrays::clean(&a)) else {
            let seg = arrays::middle_segment(&path, &bay.getattr(intern!(ctx.py, "c"))?)?;
            if arrays::along(&seg, &bay.getattr(intern!(ctx.py, "t"))?)?.is_none_or(|cos| cos < 0.9)
            {
                return Ok(false);
            }
            continue;
        };
        let mut closest = None;
        for pair in pts.windows(2) {
            let distance = norm(sub(add(pair[0], pair[1]), mul(body.c, 2.0)));
            if closest.is_none_or(|(d, _)| distance < d) || distance.is_nan() {
                closest = Some((distance, sub(pair[1], pair[0])));
                if distance.is_nan() {
                    break;
                }
            }
        }
        let (_, seg) = closest
            .ok_or_else(|| PyValueError::new_err("attempt to get argmin of an empty sequence"))?;
        let length = norm(seg);
        if length < 1e-6 || arrays::dot(ctx.py, div(seg, length), body.t)?.abs() < 0.9 {
            return Ok(false);
        }
    }
    Ok(true)
}

pub(super) fn shifted<'py>(ctx: &Ctx<'py>, bay: &Obj<'py>, along: f64) -> PyResult<Obj<'py>> {
    let t = bay.getattr(intern!(ctx.py, "t"))?;
    let c = arrays::plus(ctx.py, center(bay)?, point(&t)?, along)?;
    ctx.ctor.call1((
        array(ctx.py, c),
        t,
        bay.getattr(intern!(ctx.py, "n"))?,
        bay.getattr(intern!(ctx.py, "label"))?,
        bay.getattr(intern!(ctx.py, "synth"))?,
        bay.getattr(intern!(ctx.py, "length"))?,
        bay.getattr(intern!(ctx.py, "width"))?,
    ))
}

pub(super) fn place<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    bay: &Obj<'py>,
    parallel_ok: bool,
) -> PyResult<Option<Obj<'py>>> {
    if !usable(ctx, st, bay, false)? {
        return Ok(None);
    }
    if !lane_hit(ctx, st, bay)? || parallel_ok && parallel(ctx, st, bay)? {
        return Ok(Some(bay.clone()));
    }
    for k in 1..=4 {
        let distance = f64::from(k) * 3.0;
        for step in [distance, -distance] {
            let candidate = shifted(ctx, bay, step)?;
            if usable(ctx, st, &candidate, false)? && !lane_hit(ctx, st, &candidate)? {
                return Ok(Some(candidate));
            }
        }
    }
    Ok(None)
}

fn bounds(pts: &[P]) -> PyResult<[f64; 4]> {
    let Some(&[x, y]) = pts.first() else {
        return Err(PyValueError::new_err(
            "zero-size array to reduction operation minimum which has no identity",
        ));
    };
    let mut result = [x, y, x, y];
    for p in &pts[1..] {
        for j in 0..2 {
            if p[j] <= result[j] || p[j].is_nan() {
                result[j] = p[j]
            }
            if p[j] >= result[j + 2] || p[j].is_nan() {
                result[j + 2] = p[j]
            }
        }
    }
    Ok(result)
}

fn boxes<'py>(st: &Obj<'py>) -> PyResult<Obj<'py>> {
    let name = intern!(st.py(), "_obs_bb");
    if let Some(bb) = st.getattr_opt(name)?.filter(|b| !b.is_none()) {
        return Ok(bb);
    }
    let rings = st
        .getattr(intern!(st.py(), "obstacles"))?
        .try_iter()?
        .collect::<PyResult<Vec<_>>>()?;
    let rows: Option<Vec<_>> = rings
        .iter()
        .map(|o| arrays::clean(o).and_then(|pts| bounds(&pts).ok()))
        .collect();
    let bb = match rows {
        Some(rows) if !rows.is_empty() => arr2(&rows).into_pyarray(st.py()).into_any(),
        _ => arrays::boxes(st.py(), &rings)?,
    };
    st.setattr(name, &bb)?;
    Ok(bb)
}

fn nearby(bb: &Obj<'_>, [x0, y0, x1, y1]: [f64; 4]) -> PyResult<Vec<usize>> {
    let mut near = Vec::new();
    if let Ok(a) = bb.cast_exact::<PyArray2<f64>>() {
        if a.is_aligned() && a.shape()[1] == 4 {
            if let Ok(v) = a.try_readonly() {
                for (i, b) in v.as_array().rows().into_iter().enumerate() {
                    if b[0] <= x1 && b[2] >= x0 && b[1] <= y1 && b[3] >= y0 {
                        near.push(i)
                    }
                }
                return Ok(near);
            }
        }
    }
    for (i, b) in bb.try_iter()?.enumerate() {
        let b = b?;
        let coord = |j: usize| b.get_item(j)?.extract::<f64>();
        if coord(0)? <= x1 && coord(2)? >= x0 && coord(1)? <= y1 && coord(3)? >= y0 {
            near.push(i)
        }
    }
    Ok(near)
}

pub(super) fn usable<'py>(
    ctx: &Ctx<'py>,
    st: &Obj<'py>,
    bay: &Obj<'py>,
    lanes: bool,
) -> PyResult<bool> {
    if lanes && lane_hit(ctx, st, bay)? {
        return Ok(false);
    }
    let corners = Body::read(bay)?.rect(ctx.py)?;
    let near = nearby(&boxes(st)?, bounds(&corners)?)?;
    let streets = st.getattr(intern!(ctx.py, "streets"))?;
    let c = bay.getattr(intern!(ctx.py, "c"))?;
    let contains = intern!(ctx.py, "contains");
    if !near.is_empty() || streets.is_truthy()? {
        let rect = matrix(ctx.py, &corners);
        let pts = [
            rect.get_item(0)?,
            rect.get_item(1)?,
            rect.get_item(2)?,
            rect.get_item(3)?,
            c.clone(),
        ];
        for i in near {
            let ob = st.getattr(intern!(ctx.py, "obstacles"))?.get_item(i)?;
            for p in &pts {
                if ctx.bs.call_method1(contains, (&ob, p))?.is_truthy()? {
                    return Ok(false);
                }
            }
            for q in ob.try_iter()? {
                if ctx.bs.call_method1(contains, (&rect, q?))?.is_truthy()? {
                    return Ok(false);
                }
            }
        }
        for street in streets.try_iter()? {
            let s = street?;
            if !s
                .call_method1(intern!(ctx.py, "get"), (intern!(ctx.py, "level"), 0.0))?
                .eq(0.0)?
            {
                continue;
            }
            let xy = s.get_item(intern!(ctx.py, "xy"))?;
            for p in &pts {
                if ctx
                    .bs
                    .call_method1(intern!(ctx.py, "dist_to_path"), (&xy, p))?
                    .extract::<f64>()?
                    < STREET_CLEAR
                {
                    return Ok(false);
                }
            }
        }
    }
    for platform in st.getattr(intern!(ctx.py, "platforms"))?.try_iter()? {
        let pl = platform?;
        if pl
            .get_item(intern!(ctx.py, "kind"))?
            .eq(intern!(ctx.py, "polygon"))?
            && ctx
                .bs
                .call_method1(contains, (pl.get_item(intern!(ctx.py, "xy"))?, &c))?
                .is_truthy()?
        {
            return Ok(false);
        }
    }
    Ok(true)
}
