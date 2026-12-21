//! Frame-independent loops over mapgeom.Features offsets. Coordinates are
//! interleaved x,y pairs in the frame requested by the caller.
use std::ops::Range;

pub struct Layout<'a> {
    parts: &'a [i64],
    rings: &'a [i64],
    coords: &'a [i64],
}

fn valid(offsets: &[i64], limit: usize) -> bool {
    !offsets.is_empty()
        && offsets[0] >= 0
        && offsets[offsets.len() - 1] <= limit as i64
        && offsets.windows(2).all(|w| w[0] <= w[1])
}

impl<'a> Layout<'a> {
    pub fn new(
        parts: &'a [i64],
        rings: &'a [i64],
        coords: &'a [i64],
        points: usize,
    ) -> Result<Self, &'static str> {
        if !valid(coords, points)
            || !valid(rings, coords.len() - 1)
            || !valid(parts, rings.len() - 1)
        {
            return Err("invalid feature bounds offsets");
        }
        Ok(Self {
            parts,
            rings,
            coords,
        })
    }

    pub fn count(&self) -> usize {
        self.parts.len() - 1
    }

    pub fn point(&self, i: usize) -> usize {
        self.coords[self.rings[self.parts[i] as usize] as usize] as usize
    }

    fn outer(&self, i: usize) -> Option<Range<usize>> {
        let part = self.parts[i] as usize;
        if self.parts[i] == self.parts[i + 1] || self.rings[part] == self.rings[part + 1] {
            return None;
        }
        let ring = self.rings[part] as usize;
        let start = self.coords[ring] as usize;
        let end = self.coords[ring + 1] as usize;
        (end - start >= 4).then(|| start..end - 1)
    }

    /// Match np.cumsum on the entire point sequence, including holes and
    /// ineligible rows. Only the two prefix values at a ring's ends matter.
    pub fn centres(&self, xy: &[f64], already_summed: bool) -> (Vec<f64>, Vec<f64>) {
        let (mut x, mut y) = (
            Vec::with_capacity(self.count()),
            Vec::with_capacity(self.count()),
        );
        let mut next = 0;
        let mut sum = [0., 0.];
        let mut prefix = |end: usize| {
            if already_summed {
                return if end == 0 {
                    [0., 0.]
                } else {
                    [xy[2 * end - 2], xy[2 * end - 1]]
                };
            }
            if next == 0 && end > 0 {
                sum = [xy[0], xy[1]];
                next = 1;
            }
            for point in xy[2 * next..2 * end].chunks_exact(2) {
                sum[0] += point[0];
                sum[1] += point[1];
            }
            next = end;
            sum
        };
        for i in 0..self.count() {
            if let Some(outer) = self.outer(i) {
                let start = prefix(outer.start);
                let end = prefix(outer.end);
                let n = outer.len() as f64;
                x.push((end[0] - start[0]) / n);
                y.push((end[1] - start[1]) / n);
            } else {
                x.push(f64::NAN);
                y.push(f64::NAN);
            }
        }
        (x, y)
    }

    /// Extremum order is immaterial for ordinary numbers. If signed zero
    /// or a NaN occurs, ask NumPy to keep its exact platform reduction tree.
    pub fn boxes(&self, xy: &[f64]) -> Option<Vec<f64>> {
        let mut out = Vec::with_capacity(self.count() * 4);
        let mut start = self.point(0);
        for i in 1..=self.count() {
            let end = self.point(i);
            let mut b = EMPTY;
            for p in xy[2 * start..2 * end].chunks_exact(2) {
                for axis in 0..2 {
                    let v = p[axis];
                    if v.to_bits() == (-0.0f64).to_bits() || v.is_nan() {
                        return None;
                    }
                    if v < b[axis] {
                        b[axis] = v;
                    }
                    if v > b[axis + 2] {
                        b[axis + 2] = v;
                    }
                }
            }
            out.extend_from_slice(&b);
            start = end;
        }
        Some(out)
    }
}

pub const EMPTY: [f64; 4] = [
    f64::INFINITY,
    f64::INFINITY,
    f64::NEG_INFINITY,
    f64::NEG_INFINITY,
];

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn centre_keeps_the_global_prefix_order() {
        // The unrelated first point affects floating point cancellation.
        let t = Layout::new(&[0, 1, 2, 2], &[0, 1, 3], &[0, 1, 5, 6], 6).unwrap();
        let xy = [1e18, 0., 1., 3., 1., 6., 1., 9., 1., 3., 1e5, 1e5];
        let (x, y) = t.centres(&xy, false);
        assert_eq!(x[1], 0.);
        assert_eq!(y[1], 6.);
        assert!(x[0].is_nan() && y[2].is_nan());
    }
    #[test]
    fn bounds_include_all_parts_and_preserve_empty_rows() {
        let t = Layout::new(&[0, 0, 2, 3], &[0, 1, 3, 4], &[0, 1, 2, 3, 3], 3).unwrap();
        let b = t.boxes(&[0., 0., 4., -8., -2., 10.]).unwrap();
        assert_eq!(&b[..4], EMPTY);
        assert_eq!(&b[4..8], [-2., -8., 4., 10.]);
        assert_eq!(&b[8..], EMPTY);
    }
    #[test]
    fn signed_zero_and_nan_request_original_reductions() {
        let t = Layout::new(&[0, 1], &[0, 1], &[0, 1], 1).unwrap();
        assert!(t.boxes(&[-0., 2.]).is_none());
        assert!(t.boxes(&[2., f64::NAN]).is_none());
    }
    #[test]
    fn validate_every_offset_before_indexing() {
        assert!(Layout::new(&[0, 2], &[0, 1], &[0, 1], 1).is_err());
        assert!(Layout::new(&[0, 1], &[0, 2], &[0, 1], 1).is_err());
        assert!(Layout::new(&[0, 1], &[0, 1], &[1, 0], 1).is_err());
        assert!(Layout::new(&[0], &[0], &[], 0).is_err());
    }
}
