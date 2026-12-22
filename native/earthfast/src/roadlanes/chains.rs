//! Fill lane counts only between two distinct agreeing highway pieces.
//! Ends are stored in pairs. Each pair of nearby ends is tested once.
use std::collections::HashMap;

const NONE: usize = usize::MAX;
const MANY: usize = usize::MAX - 1;
type Point = [f64; 2];

fn delta(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1]]
}
fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}
fn norm(t: Point) -> f64 {
    dot(t, t).sqrt()
}

struct End {
    feature: usize,
    class: i64,
    flow: i8,
    p: Point,
    tangent: Point,
}

impl End {
    fn new(feature: usize, class: i64, flow: i8, p: Point, other: Point) -> Self {
        let [x, y] = delta(other, p);
        let len = norm([x, y]);
        Self {
            feature,
            class,
            flow,
            p,
            tangent: [x / len, y / len],
        }
    }
    fn aligned(&self, other: &Self) -> bool {
        self.feature != other.feature
            && self.class == other.class
            && self.flow == -other.flow
            && norm(delta(self.p, other.p)) <= 0.75
            && dot(self.tangent, other.tangent) < -0.9
    }
}

pub(crate) struct Chains {
    origin: Point,
    scale: Point,
    ends: Vec<End>,
}

impl Chains {
    pub(crate) fn new(origin: Point, scale: Point) -> Self {
        Self {
            origin,
            scale,
            ends: Vec::new(),
        }
    }

    /// Add each eligible single-ring feature at most once. Keep just the
    /// first and last two retained points, comparing adjacent *raw* points.
    pub(crate) fn add(
        &mut self,
        feature: usize,
        class: i64,
        direction: f64,
        points: impl IntoIterator<Item = Point>,
    ) -> Result<(), &'static str> {
        let mut points = points.into_iter().map(|[x, y]| {
            [
                (x - self.origin[0]) * self.scale[0],
                (y - self.origin[1]) * self.scale[1],
            ]
        });
        let Some(first) = points.next() else {
            return Ok(());
        };
        let mut second = None;
        let (mut prev, mut last, mut raw) = (first, first, first);
        for p in points {
            if norm(delta(p, raw)) > 0.01 {
                second.get_or_insert(p);
                prev = last;
                last = p;
            }
            raw = p;
        }
        let Some(second) = second else { return Ok(()) };
        if direction.is_nan() {
            return Err("cannot convert float NaN to integer");
        }
        let sign = if direction > 0. {
            1
        } else if direction < 0. {
            -1
        } else {
            0
        };
        self.ends
            .push(End::new(feature, class, -sign, first, second));
        self.ends.push(End::new(feature, class, sign, last, prev));
        Ok(())
    }

    pub(crate) fn fill<T: Copy + Eq, Id: Ord>(
        self,
        counts: &mut [Option<T>],
        connectors: impl IntoIterator<Item = (usize, f64, Id)>,
    ) {
        let ends = self.ends;
        if ends.is_empty() {
            return;
        }
        // Group only endpoint IDs. Sorting also removes the need to
        // allocate two independent connector vectors per highway.
        let mut ids = Vec::new();
        {
            let mut first = vec![NONE; counts.len()];
            for i in (0..ends.len()).step_by(2) {
                first[ends[i].feature] = i;
            }
            for (f, start, id) in connectors {
                let Some(&i) = first.get(f) else { continue };
                if i == NONE {
                    continue;
                }
                if start.abs() < 0.001 {
                    ids.push((i, id));
                } else if (start - 1.).abs() < 0.001 {
                    ids.push((i + 1, id));
                }
            }
        }
        ids.sort_unstable();
        ids.dedup();
        let mut offsets = vec![0; ends.len() + 1];
        for &(i, _) in &ids {
            offsets[i + 1] += 1;
        }
        for i in 0..ends.len() {
            offsets[i + 1] += offsets[i];
        }
        let keys = |i: usize| &ids[offsets[i]..offsets[i + 1]];
        let mut choices = vec![NONE; ends.len()];
        // A bucket is a linked list of earlier ends. No map iteration can
        // influence order, and an ambiguous end can never become unique.
        {
            let mut buckets = HashMap::with_capacity(ends.len());
            let mut next = Vec::with_capacity(ends.len());
            for (i, e) in ends.iter().enumerate() {
                let x = e.p[0].floor() as i64;
                let y = e.p[1].floor() as i64;
                for u in x.saturating_sub(1)..=x.saturating_add(1) {
                    for v in y.saturating_sub(1)..=y.saturating_add(1) {
                        let Some(&head) = buckets.get(&(u, v)) else {
                            continue;
                        };
                        let mut j: usize = head;
                        while j != NONE {
                            if e.aligned(&ends[j]) && compatible(keys(i), keys(j)) {
                                choices[i] = if choices[i] == NONE { j } else { MANY };
                                choices[j] = if choices[j] == NONE { i } else { MANY };
                            }
                            j = next[j];
                        }
                    }
                }
                next.push(buckets.insert((x, y), i).unwrap_or(NONE));
            }
        }
        drop(ids);
        drop(offsets);
        // Reciprocal matches have degree at most two. Traverse each gap
        // once with one reusable vector acting as both queue and result.
        let mut seen = vec![false; ends.len() / 2];
        let mut component = Vec::new();
        for start in 0..seen.len() {
            if seen[start] || counts[ends[start * 2].feature].is_some() {
                continue;
            }
            seen[start] = true;
            component.clear();
            component.push(start);
            let mut cursor = 0;
            let mut outside = [NONE; 2];
            let mut n = 0;
            let mut closed = true;
            while cursor < component.len() {
                let at = component[cursor] * 2;
                cursor += 1;
                for i in [at, at + 1] {
                    let j = choices[i];
                    if j >= ends.len() || choices[j] != i {
                        closed = false;
                        continue;
                    }
                    let f = ends[j].feature;
                    if counts[f].is_some() {
                        if n < 2 {
                            outside[n] = f;
                        }
                        n += 1;
                    } else if !seen[j / 2] {
                        seen[j / 2] = true;
                        component.push(j / 2);
                    }
                }
            }
            let [a, b] = outside;
            if closed && n == 2 && a != b && counts[a] == counts[b] {
                for &piece in &component {
                    counts[ends[piece * 2].feature] = counts[a];
                }
            }
        }
    }
}

// A missing connector set leaves geometry authoritative. Otherwise at
// least one ID must be shared. IDs can be UTF-8 text or borrowed UCS-4.
fn compatible<Id: Ord>(mut a: &[(usize, Id)], mut b: &[(usize, Id)]) -> bool {
    if a.is_empty() || b.is_empty() {
        return true;
    }
    while let (Some(x), Some(y)) = (a.first(), b.first()) {
        match x.1.cmp(&y.1) {
            std::cmp::Ordering::Less => a = &a[1..],
            std::cmp::Ordering::Greater => b = &b[1..],
            std::cmp::Ordering::Equal => return true,
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reciprocal_only_at_a_fork() {
        let mut graph = Chains::new([0.; 2], [1.; 2]);
        for (i, x) in [0., 10., 20., 0.].into_iter().enumerate() {
            graph.add(i, 1, 1., [[x, 0.], [x + 10., 0.]]).unwrap();
        }
        let mut counts = [Some(3), None, Some(3), Some(3)];
        graph.fill(&mut counts, [(0, 1., "a"), (1, 0., "a"), (3, 1., "a")]);
        assert_eq!(counts[1], None);
    }

    #[test]
    fn reversed_chain_and_distinct_endpoint_ids() {
        for (id, want) in [("join", Some(2)), ("other", None)] {
            let mut graph = Chains::new([0.; 2], [1.; 2]);
            graph.add(0, 1, 1., [[0., 0.], [10., 0.]]).unwrap();
            graph
                .add(1, 1, -1., [[20., 0.], [20., 0.], [10., 0.]])
                .unwrap();
            graph.add(2, 1, 1., [[20., 0.], [30., 0.]]).unwrap();
            let mut counts = [Some(2), None, Some(2)];
            graph.fill(
                &mut counts,
                [(1, 1., id), (0, 1., "join"), (1, 1., "x"), (0, 1., "join")],
            );
            assert_eq!(counts[1], want);
        }
    }

    #[test]
    fn tiny_consecutive_steps_do_not_accumulate_into_an_extra_segment() {
        let mut graph = Chains::new([0.; 2], [1.; 2]);
        graph
            .add(0, 1, 0., (0..100).map(|k| [k as f64 * 0.009, 0.]))
            .unwrap();
        assert!(graph.ends.is_empty());
        assert!(graph.add(1, 1, f64::NAN, [[0., 0.], [10., 0.]]).is_err());
    }
}
