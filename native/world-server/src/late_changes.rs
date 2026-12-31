//! Ground affected by replanning a cell with late lidar.
//! The caller projects the ordered samples before binning them in degrees.
use std::collections::{BTreeMap, VecDeque};

pub type Point = [f64; 2];
pub type Bounds = [f64; 4];
pub struct Field<'a> {
    pub shape: &'a [usize],
    pub data: &'a [f64],
}

pub struct Line<'a> {
    /// Opaque equality key for (feature, original coordinate bytes).
    pub key: usize,
    pub xy: &'a [Point],
    /// Half width, road half width and max wall. None denotes a deck.
    pub widths: Option<[f64; 3]>,
    /// Heights, widening, cutting and bank. Decks only use slot zero (rows).
    pub fields: [Option<Field<'a>>; 4],
}

fn moved(old: &Line<'_>, new: &Line<'_>, same: f64, mask: &mut [bool]) -> Result<(), String> {
    if old.widths != new.widths || old.xy.len() != new.xy.len() {
        mask.fill(true);
        return Ok(());
    }
    for (slot, (a, b)) in old.fields.iter().zip(&new.fields).enumerate() {
        let (a, b) = match (a, b) {
            (None, None) => continue,
            (Some(a), Some(b)) if a.shape == b.shape => (a, b),
            _ => {
                mask.fill(true);
                return Ok(());
            }
        };
        let Some(&rows) = a.shape.first() else {
            return Err("expected station rows".into());
        };
        if rows == 0 {
            return Err("cannot reshape array of size 0 into shape (0,newaxis)".into());
        }
        let cols = a.data.len() / rows;
        if cols == 0 {
            continue;
        }
        let tol = match (slot, old.widths) {
            (3, Some([half, ..])) => same / if half < 1.0 { 1.0 } else { half },
            _ => same,
        };
        let differs = |(&x, &y): (&f64, &f64)| (x - y).abs() > tol || x.is_nan() != y.is_nan();
        if old.widths.is_none() {
            if a.data.iter().zip(b.data).any(differs) {
                mask.fill(true);
                return Ok(());
            }
        } else {
            // Cutting rows describe segments. Mark their starting stations.
            if rows > mask.len() {
                return Err("more plan rows than stations".into());
            }
            for ((x, y), flag) in a
                .data
                .chunks_exact(cols)
                .zip(b.data.chunks_exact(cols))
                .zip(mask.iter_mut())
            {
                *flag |= x.iter().zip(y).any(differs);
            }
        }
    }
    Ok(())
}

fn sample(xy: &[Point], mask: &[bool], step: f64, out: &mut Vec<Point>) -> Result<(), String> {
    if xy.len() < 2 {
        if mask.first() == Some(&true) {
            out.push(xy[0])
        }
        return Ok(());
    }
    let segments = || {
        xy.windows(2)
            .zip(mask.windows(2))
            .filter(|(_, m)| m[0] || m[1])
            .map(|(s, _)| (s[0], s[1]))
    };
    let mut longest: f64 = 0.0;
    let mut count = 0usize;
    for (a, b) in segments() {
        let length = libm::hypot(b[0] - a[0], b[1] - a[1]);
        if !length.is_finite() {
            return Err("cannot convert float NaN to integer".into());
        }
        longest = longest.max(length);
        count += 1;
    }
    if count == 0 {
        return Ok(());
    }
    // Positive float floor division and linspace, including the exact last point.
    let intervals = ((longest - longest % step) / step).round() as usize;
    let n = intervals.checked_add(2).ok_or("too many samples")?;
    out.try_reserve(count.checked_mul(n).ok_or("too many samples")?)
        .map_err(|_| "too many samples")?;
    let scale = 1.0 / (n - 1) as f64;
    for (a, b) in segments() {
        for i in 0..n {
            let t = if i == n - 1 { 1.0 } else { i as f64 * scale };
            out.push([a[0] * (1.0 - t) + b[0] * t, a[1] * (1.0 - t) + b[1] * t]);
        }
    }
    Ok(())
}

/// Match in arrival order. Emit remaining old lines grouped by first appearance.
pub fn samples(
    old: &[Line<'_>],
    new: &[Line<'_>],
    same: f64,
    step: f64,
    out: &mut Vec<Point>,
) -> Result<(), String> {
    if !(step > 0. && step.is_finite()) {
        return Err("invalid sampling step".into());
    }
    let mut groups = Vec::<VecDeque<&Line<'_>>>::new();
    let mut lookup = BTreeMap::new();
    for line in old {
        let index = *lookup.entry(line.key).or_insert_with(|| {
            groups.push(VecDeque::new());
            groups.len() - 1
        });
        groups[index].push_back(line);
    }
    let mut mask = Vec::new();
    for current in new {
        let prior = lookup
            .get(&current.key)
            .and_then(|&i| groups[i].pop_front());
        mask.clear();
        mask.resize(current.xy.len(), prior.is_none());
        if let Some(previous) = prior {
            moved(previous, current, same, &mut mask)?;
        }
        sample(current.xy, &mask, step, out)?;
    }
    for previous in groups.into_iter().flatten() {
        mask.clear();
        mask.resize(previous.xy.len(), true);
        sample(previous.xy, &mask, step, out)?;
    }
    Ok(())
}

fn index(offset: f64) -> i64 {
    let v = offset.floor();
    if v.is_finite() && v < i64::MAX as f64 {
        v as i64
    } else {
        i64::MIN
    }
}

/// Tight bounds on the rim prevent nearby cells chaining across a whole city.
/// Interior squares are coalesced into horizontal runs, after the sorted rim.
pub fn boxes(lat: &[f64], lon: &[f64], [s, w, n, e]: Bounds, bins: i64, step: f64) -> Vec<Bounds> {
    let (dy, dx) = ((n - s) / bins as f64, (e - w) / bins as f64);
    let mut rim = BTreeMap::new();
    let mut rows = BTreeMap::new();
    for (&y, &x) in lat.iter().zip(lon) {
        let (j, i) = (index((y - s) / dy), index((x - w) / dx));
        if j <= 0 || j >= bins - 1 || i <= 0 || i >= bins - 1 {
            let r = rim.entry((j, i)).or_insert([y, x, y, x]);
            if y <= r[0] || y.is_nan() {
                r[0] = y
            }
            if x <= r[1] || x.is_nan() {
                r[1] = x
            }
            if y >= r[2] || y.is_nan() {
                r[2] = y
            }
            if x >= r[3] || x.is_nan() {
                r[3] = x
            }
        } else {
            rows.entry(j)
                .or_insert_with(std::collections::BTreeSet::new)
                .insert(i);
        }
    }
    let py = step / 2.0 / 111320.;
    let px = py / libm::cos(s.to_radians()).max(0.01);
    let mut out = Vec::with_capacity(rim.len() + rows.len());
    for [a, b, c, d] in rim.into_values() {
        out.push([a - py, b - px, c + py, d + px]);
    }
    for (j, row) in rows {
        let mut cols = row.into_iter().peekable();
        while let Some(start) = cols.next() {
            let mut end = start + 1;
            while cols.next_if_eq(&end).is_some() {
                end += 1
            }
            out.push([
                s + j as f64 * dy,
                w + start as f64 * dx,
                s + (j + 1) as f64 * dy,
                w + end as f64 * dx,
            ]);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_spacing_per_line_with_exact_endpoints() {
        let mut out = vec![];
        let line = [[0., 0.], [40., 0.], [43., 4.], [44., 4.]];
        sample(&line, &[false, true, false, false], 40., &mut out).unwrap();
        assert_eq!(
            out,
            [line[0], [20., 0.], line[1], line[1], [41.5, 2.], line[2]]
        );
    }

    #[test]
    fn duplicate_groups_use_first_seen_order() {
        let xy = [[1., 0.], [2., 0.], [3., 0.], [4., 0.]];
        let line = |key, i: usize| Line {
            key,
            xy: &xy[i..=i],
            widths: None,
            fields: [None, None, None, None],
        };
        let old = [line(9, 0), line(1, 1), line(9, 0), line(3, 2)];
        let new = [line(9, 0), line(4, 3)];
        let mut out = vec![];
        samples(&old, &new, 0.1, 40., &mut out).unwrap();
        assert_eq!(out, [xy[3], xy[0], xy[1], xy[2]]);
    }

    #[test]
    fn sorted_rim_then_runs_with_gaps() {
        let out = boxes(
            &[2., 1., 1., 1., 1., 0.5, -1., 0.25],
            &[1., 4., 2., 1., 2., 3.5, 1., 3.25],
            [0., 0., 16., 16.],
            16,
            40.,
        );
        let pad = 20. / 111320.;
        assert_eq!(
            out,
            [
                [-1. - pad, 1. - pad, -1. + pad, 1. + pad],
                [0.25 - pad, 3.25 - pad, 0.5 + pad, 3.5 + pad],
                [1., 1., 2., 3.],
                [1., 4., 2., 5.],
                [2., 1., 3., 2.]
            ]
        );
    }

    #[test]
    fn cutting_rows_are_station_prefixes() {
        let line = |cut: &'static [f64]| Line {
            key: 0,
            xy: &[[0., 0.], [1., 0.], [2., 0.]],
            widths: Some([2., 1., 3.]),
            fields: [
                None,
                None,
                Some(Field {
                    shape: &[2, 2],
                    data: cut,
                }),
                None,
            ],
        };
        let mut flags = [false; 3];
        moved(
            &line(&[0., f64::NAN, 1., 2.]),
            &line(&[0.1, f64::NAN, 1., f64::NAN]),
            0.1,
            &mut flags,
        )
        .unwrap();
        assert_eq!(flags, [false, true, false]);
    }
}
