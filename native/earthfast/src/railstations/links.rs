//! Chain elevated paths and stairs, then add unclaimed crossings at track level.
use super::*;
use crate::busstation::{inside, rows};
use numpy::PyArrayMethods;
use std::collections::{BTreeMap, BTreeSet};

struct Way<'p> {
    obj: Obj<'p>,
    id: String,
    cls: String,
    path: Obj<'p>,
    pts: Vec<Point>,
    level: f64,
    span: Option<&'static str>,
}
fn tag(w: &Obj, key: &str) -> PyResult<Option<String>> {
    let tags = w.call_method1("get", ("tags",))?;
    if !tags.is_truthy()? {
        return Ok(None);
    }
    let v = tags.call_method1("get", (key,))?;
    if v.is_truthy()? {
        Ok(Some(v.str()?.extract()?))
    } else {
        Ok(None)
    }
}
#[pyfunction]
pub(super) fn rail_span_kind(w: &Obj) -> PyResult<Option<&'static str>> {
    let mut share = [0., 0.];
    let spans = w.call_method1("get", ("spans",))?;
    if spans.is_truthy()? {
        for s in spans.try_iter()? {
            let s = s?;
            let kind = s.get_item(2)?;
            for (i, k) in ["bridge", "tunnel"].iter().enumerate() {
                if kind.eq(*k)? {
                    share[i] +=
                        s.get_item(1)?.extract::<f64>()? - s.get_item(0)?.extract::<f64>()?;
                }
            }
        }
    }
    for (i, k) in ["bridge", "tunnel"].iter().enumerate() {
        if tag(w, k)?.is_some_and(|v| v != "no") {
            share[i] = f64::max(share[i], 1.);
        }
    }
    let i = usize::from(share[1] > share[0]);
    Ok((share[i] >= 0.4).then_some(["bridge", "tunnel"][i]))
}
fn width(w: &Obj, rs: &Bound<'_, PyModule>) -> PyResult<f64> {
    Ok(rs
        .call_method1(
            "_num",
            (w.get_item("tags")?.call_method1("get", ("width",))?,),
        )?
        .extract::<Option<f64>>()?
        .unwrap_or(0.))
}
fn all_inside(w: &Way, cross: &[(usize, f64)], rings: &[Vec<Point>]) -> bool {
    let mut s = vec![0.];
    for v in w.pts.windows(2) {
        s.push(s.last().unwrap() + (v[1] - v[0]).norm());
    }
    let a: Vec<_> = cross.iter().map(|c| c.1).collect();
    let xs = crate::dm::interp(
        &a,
        &s,
        &w.pts.iter().map(|p| p.0).collect::<Vec<_>>(),
        None,
        None,
    );
    let ys = crate::dm::interp(
        &a,
        &s,
        &w.pts.iter().map(|p| p.1).collect::<Vec<_>>(),
        None,
        None,
    );
    xs.into_iter()
        .zip(ys)
        .all(|(x, y)| rings.iter().any(|r| inside(r, Point(x, y))))
}
#[pyfunction]
fn rail_links<'p>(
    py: Python<'p>,
    items: Vec<Obj<'p>>,
    tracks: &Obj<'p>,
    platforms: Vec<Obj<'p>>,
    hub: &Obj<'p>,
) -> PyResult<List<'p>> {
    let rs = py.import("railstations")?;
    let hub = point(hub)?;
    let mut ways = vec![];
    for it in items {
        if !it.get_item("layer")?.eq("roads")? {
            continue;
        }
        let cls: String = it.get_item("cls")?.extract()?;
        if !matches!(
            cls.as_str(),
            "footway" | "pedestrian" | "corridor" | "path" | "steps" | "cycleway"
        ) {
            continue;
        }
        let raw = it.get_item("xy")?;
        if raw.len()? < 2 {
            continue;
        }
        let sub = it.call_method1("get", ("subclass",))?;
        if sub.eq("sidewalk")? || sub.eq("crosswalk")? {
            continue;
        }
        let path = py
            .import("numpy")?
            .call_method1("asarray", (raw, "float64"))?;
        if (point(&path.call_method1("mean", (0,))?)? - hub).norm() >= 440. {
            continue;
        }
        let pts = points(path.extract()?)?;
        let id = it.get_item("id")?.extract()?;
        let level = super::layout::val(&it, "level")?;
        let span = rail_span_kind(&it)?;
        ways.push(Way {
            obj: it,
            id,
            cls,
            path,
            pts,
            level,
            span,
        });
    }
    ways.sort_by(|a, b| a.id.cmp(&b.id));
    let mut ends = vec![];
    let mut eligible = vec![];
    let mut marked = vec![];
    for w in &ways {
        let a = w.pts[0];
        let b = *w.pts.last().unwrap();
        ends.push([a.0, a.1, b.0, b.1]);
        let steps = w.cls == "steps";
        marked.push(w.level != 0. && !steps || w.span.is_some());
        eligible.push(
            matches!(
                w.cls.as_str(),
                "steps" | "footway" | "corridor" | "pedestrian" | "path"
            ) && (steps || w.level != 0.),
        );
    }
    let ids = crate::stationgeom::station_link_chains(
        py,
        rows(py, ends).readonly(),
        eligible.into_pyarray(py).readonly(),
        marked.into_pyarray(py).readonly(),
        2.5,
    )?;
    let mut chains: BTreeMap<i64, Vec<usize>> = BTreeMap::new();
    for (i, &k) in ids.readonly().as_slice()?.iter().enumerate() {
        if k >= 0 {
            chains.entry(k).or_default().push(i);
        }
    }
    let mut groups: Vec<_> = chains.into_values().collect();
    groups.sort_by_key(|g| g[0]);
    let mut used = BTreeSet::new();
    let out = PyList::empty(py);
    let crossings = |w: &Way| -> PyResult<Vec<(usize, f64)>> {
        rs.call_method1("_crossings", (&w.path, tracks))?.extract()
    };
    for members in groups {
        let mains: Vec<_> = members
            .iter()
            .map(|&i| &ways[i])
            .filter(|w| w.cls != "steps")
            .collect();
        if mains.is_empty() {
            continue;
        }
        let mut main = mains[0];
        let mut longest = f64::NEG_INFINITY;
        let mut level = 0.0f64;
        for w in &mains {
            let l = crate::levels::np_sum(
                &w.pts
                    .windows(2)
                    .map(|a| (a[1] - a[0]).norm())
                    .collect::<Vec<_>>(),
            );
            if l > longest {
                main = w;
                longest = l;
            }
        }
        for &i in &members {
            if ways[i].level.abs() > level.abs() {
                level = ways[i].level;
            }
        }
        let kind = if main.span == Some("bridge") || main.span.is_none() && level > 0. {
            "over"
        } else {
            "under"
        };
        let mut cross = crossings(main)?;
        if cross.is_empty() {
            for w in mains {
                let c = crossings(w)?;
                if c.len() > cross.len() {
                    cross = c;
                    main = w;
                }
            }
        }
        if cross.is_empty() {
            continue;
        }
        let steps: Vec<_> = members
            .iter()
            .filter(|&&i| ways[i].cls == "steps")
            .map(|&i| &ways[i].path)
            .collect();
        let ids: Vec<_> = members.iter().map(|&i| &ways[i].id).collect();
        used.extend(ids.iter().map(|id| (*id).clone()));
        let covered = tag(&main.obj, "covered")?.as_deref() == Some("yes")
            || tag(&main.obj, "tunnel")?.as_deref() == Some("building_passage")
            || main.cls == "corridor";
        let ln = rs.call_method1(
            "Link",
            (
                kind,
                &main.path,
                steps,
                level,
                ids,
                covered,
                width(&main.obj, &rs)?,
            ),
        )?;
        ln.setattr("crosses", cross)?;
        out.append(ln)?;
    }
    let rings = platforms
        .iter()
        .map(|p| points(p.getattr("ring")?.extract()?))
        .collect::<PyResult<Vec<_>>>()?;
    for w in &ways {
        if used.contains(&w.id)
            || w.level != 0.
            || w.span.is_some()
            || !matches!(
                w.cls.as_str(),
                "footway" | "path" | "pedestrian" | "cycleway"
            )
        {
            continue;
        }
        let cross = crossings(w)?;
        if cross.is_empty() || all_inside(w, &cross, &rings) {
            continue;
        }
        let ln = rs.call_method1(
            "Link",
            (
                "level",
                &w.path,
                PyList::empty(py),
                0.0,
                vec![&w.id],
                false,
                width(&w.obj, &rs)?,
            ),
        )?;
        ln.setattr("crosses", cross)?;
        out.append(ln)?;
    }
    Ok(out)
}
const OPEN_DROP_M: f64 = 2.0; // m the ground lies under the track's level beside it: the track is on a bridge
const OPEN_NEAR_M: f64 = 12.0; // m of track either side of the walkway where that ground is looked for
const OPEN_FAR_M: f64 = 50.0; // m of track either side read for its level
const OPEN_STEP_M: f64 = 2.0;

/// The points of a track (its line, the arc lengths) at the arcs `at0 + d`, None past its ends.
fn along(track: &[Point], at0: f64, d: f64) -> Option<Point> {
    let mut s = at0 + d;
    if s < 0. {
        return None;
    }
    for w in track.windows(2) {
        let l = (w[1] - w[0]).norm();
        if s <= l {
            return Some(w[0] + (w[1] - w[0]) * (s / l.max(1e-9)));
        }
        s -= l;
    }
    None
}

/// The arc length of the point of a line nearest to p.
fn arc_near(line: &[Point], p: Point) -> f64 {
    let (mut best, mut at, mut s) = (f64::INFINITY, 0., 0.);
    for w in line.windows(2) {
        let d = w[1] - w[0];
        let t = ((p - w[0]).dot(d) / d.dot(d).max(1e-9)).clamp(0., 1.);
        let dist = (w[0] + d * t - p).norm();
        if dist < best {
            (best, at) = (dist, s + d.norm() * t);
        }
        s += d.norm();
    }
    at
}

/// Whether the ground z at the offsets d along a track says that it crosses a cutting on a bridge at d = 0: somewhere
/// within OPEN_NEAR_M it lies OPEN_DROP_M under the track's level, which is the highest ground beyond that on each side,
/// the lower side's (one side alone, a slope, is no cutting).
fn on_bridge(samples: &[(f64, f64)]) -> bool {
    let top = |side: f64| {
        let far = samples.iter().filter(|(d, _)| d * side > OPEN_NEAR_M);
        far.fold(f64::NEG_INFINITY, |a, &(_, z)| a.max(z))
    };
    let level = top(-1.).min(top(1.));
    let near = samples.iter().filter(|(d, _)| d.abs() <= OPEN_NEAR_M);
    let low = near.fold(f64::INFINITY, |a, &(_, z)| a.min(z));
    level.is_finite() && low.is_finite() && level - low >= OPEN_DROP_M
}

/// Whether a station's walkway (path) passes under one of the tracks it crosses in the open, below a railway bridge:
/// no passage is dug for it (GitHub #2138: at Baldham it went 3 m under the floor of the road's cutting, its lid over
/// the lanes). crosses: [(track index, arc along path)]; ground((k, 2) points) -> their heights.
#[pyfunction]
fn underpass_in_open<'p>(
    path: &Obj<'p>,
    crosses: Vec<(usize, f64)>,
    tracks: Vec<Obj<'p>>,
    ground: &Obj<'p>,
) -> PyResult<bool> {
    let py = path.py();
    let path = points(path.extract()?)?;
    let (mut at, mut ds, mut off) = (vec![], vec![], vec![0]);
    for (k, arc) in crosses {
        let (Some(track), Some(p)) = (tracks.get(k), along(&path, arc, 0.)) else {
            continue;
        };
        let track = points(track.extract()?)?;
        let s0 = arc_near(&track, p);
        let n = (OPEN_FAR_M / OPEN_STEP_M) as i32;
        for i in -n..=n {
            let d = i as f64 * OPEN_STEP_M;
            if let Some(q) = along(&track, s0, d) {
                at.push(q);
                ds.push(d);
            }
        }
        off.push(at.len());
    }
    if at.is_empty() {
        return Ok(false);
    }
    let z: Vec<f64> = ground.call1((array(py, &at),))?.extract()?;
    if z.len() != at.len() {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "ground: one height per point",
        ));
    }
    let samples: Vec<_> = ds.into_iter().zip(z).collect();
    Ok(off.windows(2).any(|w| on_bridge(&samples[w[0]..w[1]])))
}

const CUT_EDGE_M: f64 = 0.3; // m under the track's level: still a cutting's bank
const CUT_NEAR_M: f64 = 16.0; // m along the track a cutting crossed at an angle is off it at a platform's edge
const DECK_M: f64 = 0.6; // m of slab under the track bed's level where a platform crosses a cutting

/// The ground z along a track, read every `step` m, with the cuttings it crosses on a bridge filled in: where it lies
/// OPEN_DROP_M or more under the highest ground within OPEN_FAR_M on both sides, a straight line from bank to bank.
/// Nothing else changes.
fn fill_cuts(z: &[f64], step: f64) -> Vec<f64> {
    let n = z.len();
    let reach = (OPEN_FAR_M / step.max(0.1)) as usize;
    let top = |a: usize, b: usize| z[a..b].iter().fold(f64::NEG_INFINITY, |m, &v| m.max(v));
    let depth: Vec<f64> = (0..n)
        .map(|i| top(i.saturating_sub(reach), i + 1).min(top(i, (i + reach + 1).min(n))) - z[i])
        .collect();
    let mut out = z.to_vec();
    let mut i = 0;
    while i < n {
        if !(depth[i] > CUT_EDGE_M) {
            i += 1;
            continue;
        }
        let mut j = i;
        while j < n && depth[j] > CUT_EDGE_M {
            j += 1;
        }
        // (the first and the last point are their side's highest: never in a cutting)
        if i > 0 && j < n && depth[i..j].iter().any(|&d| d >= OPEN_DROP_M) {
            let (a, b) = (z[i - 1], z[j]);
            for k in i..j {
                out[k] = a + (b - a) * (k + 1 - i) as f64 / (j + 1 - i) as f64;
            }
        }
        i = j;
    }
    out
}

/// fill_cuts for railstationmesh.reference: (the heights of a platform's track, 1 where it crosses a street's cutting
/// or one lies within CUT_NEAR_M along it, else 0).
#[pyfunction]
fn station_track_ground(z: Vec<f64>, step: f64) -> (Vec<f64>, Vec<f64>) {
    let out = fill_cuts(&z, step);
    let reach = (CUT_NEAR_M / step.max(0.1)) as usize;
    let near = (0..z.len())
        .map(|i| (i.saturating_sub(reach)..(i + reach + 1).min(z.len())).any(|k| out[k] != z[k]))
        .map(|c| if c { 1. } else { 0. })
        .collect();
    (out, near)
}

/// The foot of a platform's side walls, (heights, over): foot m under the ground, or, over a cutting of its track (near
/// over 0: station_track_ground's) with the ground more than OPEN_DROP_M under the track bed (`bed` m under the
/// platform's top), DECK_M under that; over: those points. Beside an embankment the walls go down as before. GitHub #2138: the walls reached the floor of the street under the station and closed it.
#[pyfunction]
fn station_slab_foot(
    ground: Vec<f64>,
    top: Vec<f64>,
    near: Vec<f64>,
    bed: f64,
    foot: f64,
) -> (Vec<f64>, Vec<bool>) {
    ground
        .iter()
        .zip(&top)
        .zip(&near)
        .map(|((&g, &t), &c)| {
            if c > 0. && t - bed - g > OPEN_DROP_M {
                (t - bed - DECK_M, true)
            } else {
                (g.min(t - 0.3) - foot, false)
            }
        })
        .unzip()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cuttings_are_filled_from_bank_to_bank() {
        let z = [10., 10., 9., 4., 4., 8., 11., 11.];
        assert_eq!(
            fill_cuts(&z, 4.),
            [10., 10., 10.2, 10.4, 10.6, 10.8, 11., 11.]
        );
        for same in [
            vec![10., 9., 8., 6., 4., 2.],
            vec![10., 9., 8.5, 9., 10.],
            vec![5.; 4],
            vec![],
        ] {
            assert_eq!(fill_cuts(&same, 4.), same); // (a slope, a shallow dip, flat ground)
        }
    }

    #[test]
    fn walls_end_over_a_cutting() {
        let near = vec![1., 1., 0.]; // (the third: a bank beside the track, no cutting under it)
        let (z, over) = station_slab_foot(vec![10., 4., 4.], vec![11.5; 3], near, 1.5, 0.3);
        assert_eq!((z, over), (vec![9.7, 9.4, 3.7], vec![false, true, false]));
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(station_track_ground, m)?)?;
    m.add_function(wrap_pyfunction!(station_slab_foot, m)?)?;
    m.add_function(wrap_pyfunction!(underpass_in_open, m)?)?;
    m.add_function(wrap_pyfunction!(rail_span_kind, m)?)?;
    m.add_function(wrap_pyfunction!(rail_links, m)?)
}
