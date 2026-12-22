//! Pure road range operations shared by the native server and the dev extension.
//! Kind codes are ordered like the source strings, bridge before tunnel.
/// A level rule row (start, end, its value as Python's str of it) as bridge_level_spans takes it: None where the value
/// is no number or the range is empty.
pub(crate) fn level_rule(a: f64, b: f64, v: &str) -> Option<(f64, f64, f64)> {
    let level = v.parse::<f64>().ok()?;
    (a.is_finite() && b.is_finite() && b > a && level.is_finite()).then_some((a, b, level.max(1.0)))
}

/// bridge_level_spans on slices (levelrules.rs: lidar_gap_candidates' bridge pieces).
pub(crate) fn level_spans(
    ranges: &[(f64, f64)],
    rules: &[(f64, f64, f64)],
    min_part: f64,
) -> Vec<(f64, f64, f64)> {
    let mut result = Vec::new();
    for &(a, b) in ranges {
        if !a.is_finite() || !b.is_finite() || b - a <= min_part {
            continue;
        }
        let mut cuts = vec![a, b];
        for &(s, e, _) in rules {
            if s > a && s < b {
                cuts.push(s);
            }
            if e > a && e < b {
                cuts.push(e);
            }
        }
        cuts.sort_by(f64::total_cmp);
        cuts.dedup_by(|x, y| (*x - *y).abs() <= 1e-9);
        let mut spans: Vec<(f64, f64, f64)> = Vec::new();
        for pair in cuts.windows(2) {
            let mid = (pair[0] + pair[1]) / 2.0;
            let level = rules
                .iter()
                .filter(|&&(s, e, _)| s <= mid && e >= mid)
                .map(|r| r.2)
                .fold(1.0, f64::max);
            if let Some(last) = spans.last_mut() {
                if last.2 == level {
                    last.1 = pair[1];
                    continue;
                }
            }
            spans.push((pair[0], pair[1], level));
        }
        // Do not create tiny bridge parts (nor holes): absorb them into the adjacent retained span.
        let mut i = 0;
        while spans.len() > 1 && i < spans.len() {
            if spans[i].1 - spans[i].0 <= min_part {
                if i == 0 {
                    spans[1].0 = spans[0].0;
                } else {
                    spans[i - 1].1 = spans[i].1;
                }
                spans.remove(i);
            } else {
                i += 1;
            }
        }
        for span in spans {
            if let Some(last) = result.last_mut() {
                let last: &mut (f64, f64, f64) = last;
                if (last.1 - span.0).abs() <= 1e-9 && last.2 == span.2 {
                    last.1 = span.1;
                    continue;
                }
            }
            result.push(span);
        }
    }
    result
}

pub(crate) const BRIDGE: i8 = 1;
pub(crate) const TUNNEL: i8 = 2;

pub(crate) type R = (f64, f64, i8);

pub(crate) fn cmp_r(x: &R, y: &R) -> std::cmp::Ordering {
    x.0.partial_cmp(&y.0)
        .unwrap_or(std::cmp::Ordering::Equal)
        .then(x.1.partial_cmp(&y.1).unwrap_or(std::cmp::Ordering::Equal))
        .then(x.2.cmp(&y.2))
}

/// Python's max(a, b): a unless b > a.
fn pmax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// numpy's pairwise sum of a float64 reduction (np.sum / np.mean, contiguous or a strided column: checked against
/// numpy 2.5 on 3,000 random arrays).
pub(crate) fn np_pairwise(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut res = -0.0f64;
        for &v in a {
            res += v;
        }
        res
    } else if n <= 128 {
        let mut r = [0.0f64; 8];
        r.copy_from_slice(&a[..8]);
        let mut i = 8;
        while i < n - (n % 8) {
            for j in 0..8 {
                r[j] += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        while i < n {
            res += a[i];
            i += 1;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        np_pairwise(&a[..n2]) + np_pairwise(&a[n2..])
    }
}

pub(crate) fn np_sum(a: &[f64]) -> f64 {
    if a.is_empty() {
        return 0.0;
    }
    np_pairwise(a)
}

/// Match the layer's pairwise reductions for the latitude mean and
/// segment sum. Reuse the latitude buffer once the scale is known.
pub(crate) fn ring_length(n: usize, point: impl Fn(usize) -> [f64; 2]) -> f64 {
    if n < 2 {
        return 0.;
    }
    let mut work: Vec<_> = (0..n).map(|i| point(i)[1]).collect();
    let c = libm::cos((np_sum(&work) / n as f64).to_radians());
    let mut prev = point(0);
    for (i, distance) in work[..n - 1].iter_mut().enumerate() {
        let p = point(i + 1);
        *distance = libm::hypot((p[0] - prev[0]) * c, p[1] - prev[1]);
        prev = p;
    }
    np_sum(&work[..n - 1]) * 111320.
}

/// Merge valid rows from a single feature. Flags have precedence. Each
/// subsequent level sees previous rows but never its own new fragments.
pub(crate) fn merge(
    mut out: Vec<R>,
    level: &mut [R],
    ways: &[(f64, f64)],
    mut length: impl FnMut() -> f64,
    passage_m: f64,
) -> Vec<R> {
    out.sort_by(cmp_r);
    level.sort_by(cmp_r);
    for &(mut a, b, kind) in level.iter() {
        let previous = out.len();
        for index in 0..previous {
            let (start, end, _) = out[index];
            if end <= a || start >= b {
                continue;
            }
            if start > a {
                out.push((a, start, kind));
            }
            a = pmax(a, end);
            if a >= b {
                break;
            }
        }
        if a < b {
            out.push((a, b, kind));
        }
    }
    out.sort_by(cmp_r);
    // Vec::dedup_by passes the later row first and keeps the earlier one.
    out.dedup_by(|next, prev| {
        if next.0 < prev.1 - 1e-9 || (next.0 <= prev.1 + 1e-9 && next.2 == prev.2) {
            prev.1 = pmax(prev.1, next.1);
            prev.2 = if prev.2 == TUNNEL || next.2 == TUNNEL {
                TUNNEL
            } else {
                BRIDGE
            };
            true
        } else {
            false
        }
    });
    if out.len() >= 3 {
        let mut metres = None;
        for n in 1..out.len() - 1 {
            let (a, b, kind) = out[n];
            if kind == TUNNEL
                && out[n - 1].2 == BRIDGE
                && out[n + 1].2 == BRIDGE
                && (out[n - 1].1 - a).abs() < 1e-6
                && (b - out[n + 1].0).abs() < 1e-6
            {
                let total = *metres.get_or_insert_with(&mut length);
                if (b - a) * total < passage_m {
                    out[n].2 = BRIDGE;
                }
            }
        }
        out.dedup_by(|next, prev| {
            if prev.2 == next.2 && next.0 <= prev.1 + 1e-9 {
                prev.1 = next.1;
                true
            } else {
                false
            }
        });
    }
    out.dedup_by(|next, prev| {
        if prev.2 == TUNNEL
            && next.2 == TUNNEL
            && (ways.is_empty()
                || ways
                    .iter()
                    .any(|&(s, e)| s < prev.1 - 1e-6 && e > next.0 + 1e-6))
        {
            prev.1 = next.1;
            true
        } else {
            false
        }
    });
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn flags_override_levels_and_only_towers_need_length() {
        let tags = vec![(0., 0.3, BRIDGE), (0.3, 0.4, TUNNEL), (0.4, 1., BRIDGE)];
        let mut levels = [(0., 1., BRIDGE)];
        let mut reads = 0;
        let got = merge(
            tags.clone(),
            &mut levels,
            &[],
            || {
                reads += 1;
                399.
            },
            40.,
        );
        assert_eq!(got, vec![(0., 1., BRIDGE)]);
        assert_eq!(reads, 1);
        assert_eq!(merge(tags.clone(), &mut levels, &[], || 401., 40.), tags);
        assert_eq!(
            merge(vec![(0., 0.3, TUNNEL)], &mut levels, &[], || panic!(), 40.),
            vec![(0., 0.3, TUNNEL), (0.3, 1., BRIDGE)]
        );
    }

    #[test]
    fn way_crossing_the_gap_unites_only_adjacent_tunnels() {
        let t = vec![(0., 0.2, TUNNEL), (0.3, 0.5, TUNNEL), (0.7, 1., TUNNEL)];
        assert_eq!(
            merge(
                t.clone(),
                &mut [],
                &[(0., 0.4), (0.5, 1.)],
                || panic!(),
                40.
            ),
            vec![(0., 0.5, TUNNEL), (0.7, 1., TUNNEL)]
        );
        assert_eq!(
            merge(t, &mut [], &[], || panic!(), 40.),
            vec![(0., 1., TUNNEL)]
        );
    }

    #[test]
    fn a_level_change_splits_one_continuous_bridge() {
        let rules = [
            level_rule(0.1, 0.8, "2").unwrap(),
            level_rule(0.4, 0.6, "3").unwrap(),
        ];
        assert_eq!(
            level_spans(&[(0., 1.)], &rules, 0.001),
            vec![
                (0., 0.1, 1.),
                (0.1, 0.4, 2.),
                (0.4, 0.6, 3.),
                (0.6, 0.8, 2.),
                (0.8, 1., 1.)
            ]
        );
    }
}
