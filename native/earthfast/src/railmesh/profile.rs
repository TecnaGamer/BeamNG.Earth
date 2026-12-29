//! Smooth the bed through crossings, insert the exact deck edges, and lay sleepers
//! at stations measured from the beginning of the feature.
use super::*;
use numpy::{PyArray1, PyReadonlyArray2};
use std::collections::BTreeMap;
fn check(ok: bool) -> PyResult<()> {
    if ok {
        Ok(())
    } else {
        Err(PyValueError::new_err(
            "rail profile and sample lengths differ",
        ))
    }
}
#[pyfunction]
fn rail_flush<'p>(
    py: Python<'p>,
    s: Vec<f64>,
    zb: Vec<f64>,
    blk: Vec<bool>,
    road: Vec<f64>,
) -> PyResult<Bound<'p, PyArray1<f64>>> {
    check(
        s.len() == zb.len()
            && s.len() == blk.len()
            && blk.iter().filter(|&&b| b).count() == road.len(),
    )?;
    if road.is_empty() {
        return Err(PyValueError::new_err(
            "zero-size array to reduction operation minimum which has no identity",
        ));
    }
    let head = 0.3 - 0.08 + 0.2 + 0.16;
    let hits: Vec<_> = blk
        .iter()
        .enumerate()
        .filter(|(_, b)| **b)
        .zip(road)
        .map(|((i, _), z)| {
            let target = z + 0.03 - head;
            let delta = target - zb[i];
            let grade = f64::max(1. / 60., delta.abs() / 40.);
            (s[i], target, delta, grade)
        })
        .collect();
    let result = s
        .iter()
        .zip(zb)
        .map(|(s, z)| {
            let mut low = f64::INFINITY;
            let mut high = f64::NEG_INFINITY;
            for &(a, t, d, g) in &hits {
                let dist = (s - a).abs() * g;
                if d < 0. {
                    low = low.min(t + dist)
                } else if d > 0. {
                    high = high.max(t - dist)
                }
            }
            if z.is_nan() {
                z
            } else {
                z.max(high).min(low)
            }
        })
        .collect::<Vec<_>>();
    Ok(result.into_pyarray(py))
}
#[pyfunction]
fn rail_insert_edges<'p>(
    py: Python<'p>,
    xy: Obj<'p>,
    zb: Obj<'p>,
    rec: &Obj<'p>,
) -> PyResult<(Obj<'p>, Obj<'p>, Obj<'p>, Obj<'p>)> {
    let p = points(xy.extract()?)?;
    let z: Vec<f64> = zb.extract()?;
    let mut mask: Vec<bool> = rec.get_item("blk")?.extract()?;
    let n = p.len();
    check(z.len() == n && mask.len() == n)?;
    let mut add = BTreeMap::new();
    let runs: Vec<[usize; 2]> = rec.get_item("runs")?.extract()?;
    let start: Vec<f64> = rec.get_item("start_t")?.extract()?;
    let end: Vec<f64> = rec.get_item("end_t")?.extract()?;
    for (([a, b], t0), t1) in runs.into_iter().zip(start).zip(end) {
        check(a < n && b < n)?;
        if a > 0 {
            if t0 > 0. && t0 < 1. {
                add.insert(a - 1, t0);
            } else if t0 >= 1. {
                mask[a] = false;
            }
        }
        if b + 1 < n {
            if t1 > 0. && t1 < 1. {
                add.insert(b, t1);
            } else if t1 <= 0. {
                mask[b] = false;
            }
        }
    }
    if add.is_empty() {
        return Ok((
            xy,
            zb,
            mask.into_pyarray(py).into_any(),
            (0..n as i64)
                .collect::<Vec<_>>()
                .into_pyarray(py)
                .into_any(),
        ));
    }
    let (mut q, mut zz, mut b, mut src) = (vec![], vec![], vec![], vec![]);
    for i in 0..n {
        q.push(p[i]);
        zz.push(z[i]);
        b.push(mask[i]);
        src.push(i as i64);
        if let Some(&t) = add.get(&i) {
            q.push(p[i] + (p[i + 1] - p[i]) * t);
            zz.push(z[i] + (z[i + 1] - z[i]) * t);
            b.push(false);
            src.push(-1);
        }
    }
    Ok((
        array(py, &q).into_any(),
        zz.into_pyarray(py).into_any(),
        b.into_pyarray(py).into_any(),
        src.into_pyarray(py).into_any(),
    ))
}
#[pyfunction]
fn rail_sleepers<'p>(
    py: Python<'p>,
    s: Vec<f64>,
    xy: PyReadonlyArray2<'p, f64>,
    u: PyReadonlyArray2<'p, f64>,
    top: Vec<f64>,
    i: usize,
    j: usize,
    gone: f64,
) -> PyResult<Option<Obj<'p>>> {
    let p = points(xy)?;
    let u = points(u)?;
    check(
        i < s.len()
            && j < s.len()
            && p.len() == s.len()
            && u.len() == s.len()
            && top.len() == s.len(),
    )?;
    let mut ss = crate::railfit::np_arange((s[i] / 0.6).ceil() * 0.6, s[j], 0.6);
    if gone > 0. {
        ss.retain(|t| {
            let k = (t / 0.6).round_ties_even() as u32;
            k.wrapping_mul(2654435761) as f64 / 4294967296. >= gone
        });
    }
    if ss.is_empty() {
        return Ok(None);
    }
    let interp = |v: &[f64]| crate::dm::interp(&ss, &s, v, None, None);
    let sample = |line: &[Point]| {
        let x = interp(&line.iter().map(|p| p.0).collect::<Vec<_>>());
        let y = interp(&line.iter().map(|p| p.1).collect::<Vec<_>>());
        x.into_iter()
            .zip(y)
            .map(|(x, y)| Point(x, y))
            .collect::<Vec<_>>()
    };
    let c = sample(&p);
    let across: Vec<_> = sample(&u)
        .into_iter()
        .map(|n| n / n.norm().max(1e-9))
        .collect();
    let along: Vec<_> = across.iter().map(|p| Point(p.1, -p.0)).collect();
    let z0: Vec<_> = interp(&top).iter().map(|z| z - 0.08).collect();
    let z1 = z0.iter().map(|z| z + 0.2).collect::<Vec<_>>();
    Ok(Some(
        (
            array(py, &c),
            array(py, &along),
            array(py, &across),
            z0.into_pyarray(py),
            z1.into_pyarray(py),
        )
            .into_pyobject(py)?
            .into_any(),
    ))
}
#[pyfunction]
fn rail_switch_masks<'p>(
    py: Python<'p>,
    rails: &Obj<'p>,
) -> PyResult<Vec<Bound<'p, PyArray1<bool>>>> {
    let mut tracks = vec![];
    let mut grid: BTreeMap<(i64, i64), Vec<(usize, usize)>> = BTreeMap::new();
    let cell = |p: Point| ((p.0 / 1.7).floor() as i64, (p.1 / 1.7).floor() as i64);
    for (i, r) in rails.try_iter()?.enumerate() {
        let r = r?;
        let p = points(r.get_item(3)?.extract()?)?;
        let tram = r.get_item(1)?.eq("tram")?;
        if p.len() < 2 {
            return Err(PyValueError::new_err(
                "Shape of array too small to calculate a numerical gradient",
            ));
        }
        let (normals, _) = line_axes(&p);
        if !tram {
            for (k, &pt) in p.iter().enumerate() {
                grid.entry(cell(pt)).or_default().push((i, k));
            }
        }
        tracks.push((p, normals, tram));
    }
    let mut out = vec![];
    for (i, (p, dirs, tram)) in tracks.iter().enumerate() {
        let mut mask = vec![false; p.len()];
        if !tram {
            for (j, &pt) in p.iter().enumerate() {
                let (x, y) = cell(pt);
                'near: for dx in -1..=1 {
                    for dy in -1..=1 {
                        if let Some(others) =
                            grid.get(&(x.saturating_add(dx), y.saturating_add(dy)))
                        {
                            for &(k, l) in others {
                                if i == k {
                                    continue;
                                }
                                let (pts, other, _) = &tracks[k];
                                let d = pts[l] - pt;
                                if crate::py_hypot(d.0, d.1) < 1.7
                                    && (dirs[j].1 * -other[l].0 - (-dirs[j].0) * other[l].1).abs()
                                        >= 0.087
                                {
                                    mask[j] = true;
                                    break 'near;
                                }
                            }
                        }
                    }
                }
            }
        }
        out.push(mask.into_pyarray(py));
    }
    Ok(out)
}
pub(super) const BALLAST_TOP: f64 = 1.8; // m: half the ballast's top width (railways.BALLAST_TOP_M)
pub(super) const SLEEPER_END: f64 = 1.35; // m from the track's middle to just past the sleepers' ends (1.3)
pub(super) const STREET_CLEAR: f64 = 0.5; // m the foot stays off a carriageway's edge, as at a crossed road
pub(super) const LEVEL: f64 = 1.5; // m: a street this far over or under the bed is on another level (railways.CROSSING_DZ)
pub(super) const IN_STREET: f64 = 0.35; // m: with the track's middle nearer a street's edge than this, a rail lies in the lane
const ON_GROUND: f64 = 0.2 - 0.08 + 0.16 + 0.05; // m: the rails' top over the ground, the ballast's top 5 cm over it
/// The rails' top beside a street whose edge is `room` m from the track's middle, `ground` the heights in the middle
/// and at the sleepers' ends.
pub(super) fn street_rail_top(room: f64, ground: [f64; 3]) -> f64 {
    if room < IN_STREET {
        ground[0]
    } else {
        ground[0].max(ground[1]).max(ground[2]) + ON_GROUND
    }
}
pub(super) type Street = (Vec<Point>, f64);
/// Per track vertex: the metres to the nearest street's edge on that side, 0 inside a street, infinite past `reach`.
pub(super) fn street_room(p: &[Point], side: &[Point], streets: &[Street], reach: f64) -> Vec<f64> {
    let mut room = vec![f64::INFINITY; p.len()];
    let Some(&first) = p.first() else {
        return room;
    };
    let (lo, hi) = p.iter().fold((first, first), |(a, b), q| {
        (
            Point(a.0.min(q.0), a.1.min(q.1)),
            Point(b.0.max(q.0), b.1.max(q.1)),
        )
    });
    for (line, half) in streets {
        for w in line.windows(2) {
            let d = w[1] - w[0];
            let far = half + reach;
            let bounds = [
                w[0].0.min(w[1].0) - far,
                w[0].1.min(w[1].1) - far,
                w[0].0.max(w[1].0) + far,
                w[0].1.max(w[1].1) + far,
            ];
            if bounds[0] > hi.0 || bounds[1] > hi.1 || bounds[2] < lo.0 || bounds[3] < lo.1 {
                continue;
            }
            for (i, &pt) in p.iter().enumerate() {
                if !contains(bounds, pt) {
                    continue;
                }
                // (past the street's end there is no carriageway: a square end, not a round one)
                let t = (pt - w[0]).dot(d) / d.dot(d).max(1e-9);
                let q = w[0] + d * t.clamp(0., 1.);
                let off = q - pt;
                let edge = off.norm() - half;
                if edge > reach || (!(0. ..=1.).contains(&t) && edge <= 0.) {
                    continue;
                }
                if edge <= 0. {
                    room[i] = 0.;
                } else if off.dot(side[i]) > 0. {
                    room[i] = room[i].min(edge);
                }
            }
        }
    }
    room
}
/// street_room for a side of a track's line: [(line (k, 2), half width)] -> the metres per vertex.
#[pyfunction]
fn rail_street_room<'p>(
    py: Python<'p>,
    xy: PyReadonlyArray2<'p, f64>,
    side: PyReadonlyArray2<'p, f64>,
    streets: &Obj<'p>,
    reach: f64,
) -> PyResult<Bound<'p, PyArray1<f64>>> {
    let (p, side) = (points(xy)?, points(side)?);
    check(side.len() == p.len())?;
    let mut list = vec![];
    for c in streets.try_iter()? {
        let c = c?;
        list.push((
            points(c.get_item(0)?.extract()?)?,
            c.get_item(1)?.extract()?,
        ));
    }
    Ok(street_room(&p, &side, &list, reach).into_pyarray(py))
}
/// (half width of the ballast's top, its foot's width) with `room` metres to a street's edge, the bed `over` metres
/// over the street, the foot `foot` wide without it.
pub(super) fn street_section(room: f64, over: f64, foot: f64) -> (f64, f64) {
    if over.abs() >= LEVEL {
        // on a bank over the street or in a cut under it: the bank's side ends at the street, the top stays
        let w = if room > 0. {
            foot.min((room - STREET_CLEAR).max(BALLAST_TOP + 0.01))
        } else {
            foot
        };
        return (BALLAST_TOP, w);
    }
    // (never in the lane: the sleepers' ends lie on the street there. In a street the rails lie in, it is under the ground)
    let top = room.clamp(IN_STREET, BALLAST_TOP);
    (top, foot.min((room - STREET_CLEAR).max(top + 0.01)))
}
#[pyfunction]
fn rail_foot_limits<'p>(
    py: Python<'p>,
    xy: PyReadonlyArray2<'p, f64>,
    side: PyReadonlyArray2<'p, f64>,
    foot: Vec<f64>,
    others: &Obj<'p>,
    crossers: &Obj<'p>,
) -> PyResult<Bound<'p, PyArray1<f64>>> {
    let p = points(xy)?;
    let side = points(side)?;
    let mut lim = foot;
    check(lim.len() == p.len() && side.len() == p.len())?;
    let mut clip = |line: Vec<Point>, extra: f64| {
        if line.len() < 2 {
            return;
        }
        let bbox = line.iter().fold(
            [
                f64::INFINITY,
                f64::INFINITY,
                f64::NEG_INFINITY,
                f64::NEG_INFINITY,
            ],
            |[a, b, c, d], q| [a.min(q.0), b.min(q.1), c.max(q.0), d.max(q.1)],
        );
        for (i, &pt) in p.iter().enumerate() {
            if !contains(expanded(bbox, lim[i] + (extra + 1.)), pt) {
                continue;
            }
            let mut best = f64::INFINITY;
            let mut near = Point::default();
            for w in line.windows(2) {
                let d = w[1] - w[0];
                let t = ((pt - w[0]).dot(d) / d.dot(d).max(1e-9)).clamp(0., 1.);
                let q = w[0] + d * t;
                let v = (q - pt).norm();
                if v < best {
                    best = v;
                    near = q;
                }
            }
            let edge = best - extra;
            if (near - pt).dot(side[i]) > 0. && edge > 0. && edge < lim[i] {
                lim[i] = edge;
            }
        }
    };
    for c in crossers.try_iter()? {
        let c = c?;
        clip(
            points(c.get_item(0)?.extract()?)?,
            c.get_item(1)?.extract::<f64>()? + 0.5,
        );
    }
    for t in others.try_iter()? {
        clip(points(t?.get_item(1)?.extract()?)?, 2.4 + 1.);
    }
    for v in &mut lim {
        if *v < 1.8 + 0.01 {
            *v = 1.8 + 0.01
        }
    }
    Ok(lim.into_pyarray(py))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rail_sleepers, m)?)?;
    m.add_function(wrap_pyfunction!(rail_flush, m)?)?;
    m.add_function(wrap_pyfunction!(rail_insert_edges, m)?)?;
    m.add_function(wrap_pyfunction!(rail_switch_masks, m)?)?;
    m.add_function(wrap_pyfunction!(rail_street_room, m)?)?;
    m.add_function(wrap_pyfunction!(rail_foot_limits, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn track() -> (Vec<Point>, Vec<Point>, Vec<Point>) {
        let p: Vec<_> = (0..5).map(|i| Point(5. * f64::from(i), 0.)).collect();
        (p, vec![Point(0., 1.); 5], vec![Point(0., -1.); 5])
    }
    #[test]
    fn the_room_is_to_the_edge_on_the_streets_side() {
        let (p, left, right) = track();
        let street = vec![(vec![Point(-20., 5.), Point(40., 5.)], 3.)];
        assert_eq!(street_room(&p, &left, &street, 6.5), vec![2.; 5]);
        assert_eq!(
            street_room(&p, &right, &street, 6.5),
            vec![f64::INFINITY; 5]
        );
        let far = vec![(vec![Point(-20., 15.), Point(40., 15.)], 3.)];
        assert_eq!(street_room(&p, &left, &far, 6.5), vec![f64::INFINITY; 5]);
    }
    #[test]
    fn a_track_inside_a_street_has_no_room_on_either_side_up_to_its_end() {
        let (p, left, right) = track();
        let street = vec![(vec![Point(-20., 2.), Point(11., 2.)], 3.)];
        for side in [&left, &right] {
            assert_eq!(street_room(&p, side, &street, 6.5)[..3], [0.; 3]);
            assert!(street_room(&p, side, &street, 6.5)[3] > 0.);
        }
    }
    #[test]
    fn the_ballast_never_reaches_into_the_street() {
        assert_eq!(street_section(5., 0., 2.85), (1.8, 2.85));
        assert_eq!(street_section(2.5, 0., 2.85), (1.8, 2.));
        assert_eq!(street_section(1.6, 0., 2.85), (1.6, 1.6 + 0.01));
        assert_eq!(street_section(0.5, 0., 2.85), (0.5, 0.5 + 0.01));
        assert_eq!(street_section(0., 0., 2.85), (0.35, 0.35 + 0.01));
    }
    #[test]
    fn a_track_along_a_street_stays_on_the_ground_unless_a_rail_lies_in_it() {
        assert_eq!(street_rail_top(0.2, [10., 10.1, 9.9]), 10.);
        assert!((street_rail_top(0.5, [10., 10.1, 9.9]) - 10.43).abs() < 1e-9);
    }
    #[test]
    fn a_bank_over_a_street_keeps_its_top() {
        assert_eq!(street_section(1.6, 3., 5.), (1.8, 1.8 + 0.01));
        assert_eq!(street_section(4., 3., 5.), (1.8, 3.5));
        assert_eq!(street_section(0., 3., 5.), (1.8, 5.));
    }
}
