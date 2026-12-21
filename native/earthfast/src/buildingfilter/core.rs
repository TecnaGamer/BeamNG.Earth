//! Walk GeoArrow offsets directly, without a point-by-point expansion of
//! parent rings, vertex successors, scales, or Cartesian coordinates.
use std::ops::Range;

pub struct Layout<'a> {
    parts: &'a [i64],
    rings: &'a [i64],
    coords: &'a [i64],
}

fn valid(off: &[i64], limit: usize) -> bool {
    !off.is_empty()
        && off[0] >= 0
        && off[off.len() - 1] <= limit as i64
        && off.windows(2).all(|v| v[0] <= v[1])
}

fn span(off: &[i64], i: usize) -> Range<usize> {
    off[i] as usize..off[i + 1] as usize
}

pub struct Selection {
    pub rows: Vec<i64>,
    pub parts: Vec<i64>,
    pub rings: Vec<i64>,
    pub coords: Vec<i64>,
    pub runs: Vec<Range<usize>>,
    pub points: usize,
    pub index: Vec<i64>,
}

impl<'a> Layout<'a> {
    pub fn new(
        n: usize,
        parts: &'a [i64],
        rings: &'a [i64],
        coords: &'a [i64],
        points: usize,
    ) -> Result<Self, &'static str> {
        if !valid(coords, points)
            || !valid(rings, coords.len() - 1)
            || parts.len() != n + 1
            || !valid(parts, rings.len() - 1)
        {
            return Err("invalid feature offsets");
        }
        Ok(Self {
            parts,
            rings,
            coords,
        })
    }

    fn limits(&self, part: usize) -> (usize, usize) {
        let ring = self.rings[part] as usize;
        (ring, self.coords[ring] as usize)
    }

    /// As in mapgeom.drop_huge, measure only the first outer ring. A hit
    /// collapses *all* parts of that feature, including any interior rings.
    pub fn huge(
        &self,
        polygon: &[bool],
        ll: &[f64],
        limit: f64,
        cos: impl Fn(f64) -> f64,
        pairwise: impl Fn(&[f64]) -> f64,
    ) -> Result<Vec<(usize, usize)>, &'static str> {
        let mut out = Vec::new();
        let mut terms = Vec::new();
        for (i, &is_poly) in polygon.iter().enumerate() {
            let parts = span(self.parts, i);
            if !is_poly || parts.is_empty() {
                continue;
            }
            let ring = self.rings[parts.start] as usize;
            if ring + 1 >= self.coords.len() {
                return Err("missing polygon outer ring");
            }
            let points = span(self.coords, ring);
            let n = points.len();
            if n < 3 {
                continue;
            }
            let vertices = &ll[2 * points.start..2 * points.end];
            // np.add.reduceat adds the first term to the pairwise sum of
            // the remaining terms. Reuse one buffer for both reductions.
            terms.clear();
            terms.extend(vertices.chunks_exact(2).map(|p| p[1]));
            let mean = (terms[0] + pairwise(&terms[1..])) / n as f64;
            let scale = cos(mean.to_radians()) * 111320.;
            let mut x0 = vertices[0] * scale;
            let mut y0 = vertices[1] * 110540.;
            for (j, term) in terms.iter_mut().enumerate() {
                let next = if j + 1 == n { 0 } else { 2 * (j + 1) };
                let x1 = vertices[next] * scale;
                let y1 = vertices[next + 1] * 110540.;
                *term = x0 * y1 - y0 * x1;
                x0 = x1;
                y0 = y1;
            }
            let area = 0.5 * (terms[0] + pairwise(&terms[1..])).abs();
            if area > limit {
                out.push((points.start, self.limits(parts.end).1));
            }
        }
        Ok(out)
    }

    /// Size the output from just the endpoints. The second pass visits
    /// selected children in order, without allocating part or ring indices.
    pub fn take(&self, keep: &[bool], rules: bool) -> Selection {
        let mut rows = Vec::with_capacity(keep.iter().filter(|&&v| v).count());
        let mut index = if rules {
            vec![-1; keep.len()]
        } else {
            Vec::new()
        };
        let (mut np, mut nr) = (0, 0);
        for (i, &yes) in keep.iter().enumerate() {
            if !yes {
                continue;
            }
            if rules {
                index[i] = rows.len() as i64;
            }
            rows.push(i as i64);
            let p = span(self.parts, i);
            np += p.len();
            nr += (self.rings[p.end] - self.rings[p.start]) as usize;
        }
        let mut parts = Vec::with_capacity(rows.len() + 1);
        let mut rings = Vec::with_capacity(np + 1);
        let mut coords = Vec::with_capacity(nr + 1);
        let mut runs: Vec<Range<usize>> = Vec::new();
        let mut points = 0;
        parts.push(0);
        rings.push(0);
        coords.push(0);
        for &i in &rows {
            let p = span(self.parts, i as usize);
            let (r0, c0) = self.limits(p.start);
            let (r1, c1) = self.limits(p.end);
            let dr = (coords.len() - 1) as i64 - r0 as i64;
            let dc = points as i64 - c0 as i64;
            rings.extend(self.rings[p.start + 1..p.end + 1].iter().map(|&r| r + dr));
            coords.extend(self.coords[r0 + 1..r1 + 1].iter().map(|&c| c + dc));
            // Adjacent retained features are one copy, including all holes
            // and multipart children. Empty features still have offsets.
            if c1 > c0 {
                match runs.last_mut() {
                    Some(r) if r.end == c0 => r.end = c1,
                    _ => runs.push(c0..c1),
                }
                points += c1 - c0;
            }
            parts.push((rings.len() - 1) as i64);
        }
        Selection {
            rows,
            parts,
            rings,
            coords,
            runs,
            points,
            index,
        }
    }
}

impl Selection {
    pub fn pairs(&self, source: &[f64]) -> Vec<f64> {
        let mut out = Vec::with_capacity(2 * self.points);
        for run in &self.runs {
            out.extend_from_slice(&source[2 * run.start..2 * run.end]);
        }
        out
    }
}

pub fn remap(index: &[i64], features: &[i64]) -> Result<(Vec<i32>, Vec<bool>), i64> {
    let mut rows = Vec::with_capacity(features.len());
    let mut mask = Vec::with_capacity(features.len());
    for &i in features {
        let j = if i < 0 { i + index.len() as i64 } else { i };
        let &id = index.get(j as usize).ok_or(i)?;
        mask.push(id >= 0);
        if id >= 0 {
            rows.push(id as i32);
        }
    }
    Ok((rows, mask))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_outer_controls_all_parts() {
        let layout = Layout::new(2, &[0, 2, 3], &[0, 2, 3, 4], &[0, 3, 4, 5, 7], 7).unwrap();
        let ll = [0., 0., 1., 0., 0., 1., 0.5, 0.5, 2., 2., 3., 3., 4., 4.];
        let area = 0.5 * 111320. * 110540.;
        let sum = |terms: &[f64]| terms.iter().sum();
        assert!(layout
            .huge(&[true, true], &ll, area, |_| 1., sum)
            .unwrap()
            .is_empty());
        assert_eq!(
            layout
                .huge(&[true, true], &ll, area - 1., |_| 1., sum)
                .unwrap(),
            [(0, 5)]
        );
        assert!(layout
            .huge(&[false, true], &ll, 0., |_| 1., sum)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn adjacent_children_share_a_run_without_losing_offsets() {
        let l = Layout::new(
            5,
            &[0, 1, 2, 2, 3, 4],
            &[0, 1, 3, 4, 5],
            &[0, 1, 2, 3, 4, 5],
            5,
        )
        .unwrap();
        let s = l.take(&[true, true, true, false, true], true);
        assert_eq!(s.rows, [0, 1, 2, 4]);
        assert_eq!(s.parts, [0, 1, 2, 2, 3]);
        assert_eq!(s.rings, [0, 1, 3, 4]);
        assert_eq!(s.coords, [0, 1, 2, 3, 4]);
        assert_eq!(s.runs, [0..3, 4..5]);
        assert_eq!(
            s.pairs(&[1., 2., 3., 4., 5., 6., 7., 8., 9., 10.]),
            [1., 2., 3., 4., 5., 6., 9., 10.]
        );
        assert_eq!(s.index, [0, 1, 2, -1, 3]);
        assert_eq!(
            remap(&s.index, &[3, 1, 4, 1, -1]).unwrap(),
            (vec![1, 3, 1, 3], vec![false, true, true, true, true])
        );
        assert!(l.take(&[false; 5], false).index.is_empty());
    }

    #[test]
    fn invalid_offsets_and_rules_are_rejected() {
        assert!(Layout::new(1, &[0, 2], &[0, 1], &[0, 1], 1).is_err());
        assert!(Layout::new(1, &[0, 1], &[0, 1], &[1, 0], 1).is_err());
        assert!(Layout::new(1, &[0, 1], &[0, 1], &[0, 2], 1).is_err());
        assert!(Layout::new(0, &[0], &[0], &[], 0).is_err());
        assert_eq!(remap(&[0, 1], &[-3]).unwrap_err(), -3);
    }
}
