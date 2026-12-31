//! Maximum minus minimum in every overlapping square of the anchor survey.
//! Within each band of k rows, keep suffix extrema. A window starting in
//! that band needs only its suffix and a prefix of the following band.
//! Use the same construction across columns. Work is linear in samples.
#[derive(Clone, Copy)]
struct Range {
    lo: f64,
    hi: f64,
}
impl Range {
    const EMPTY: Self = Self {
        lo: f64::INFINITY,
        hi: f64::NEG_INFINITY,
    };
    fn sample(value: f64) -> Self {
        Self {
            lo: value,
            hi: value,
        }
    }
    fn join(self, b: Self) -> Self {
        Self {
            lo: self.lo.min(b.lo),
            hi: self.hi.max(b.hi),
        }
    }
}

fn horizontal(row: &[Range], k: usize, suffix: &mut [Range], out: &mut Vec<f64>) {
    for start in (0..=row.len() - k).step_by(k) {
        let mut acc = Range::EMPTY;
        for j in (0..k).rev() {
            acc = acc.join(row[start + j]);
            suffix[j] = acc;
        }
        let mut next = Range::EMPTY;
        let count = k.min(row.len() - k - start + 1);
        for j in 0..count {
            if j > 0 {
                next = next.join(row[start + k + j - 1]);
            }
            let win = suffix[j].join(next);
            out.push(win.hi - win.lo);
        }
    }
}

// A rolling band for projected terrain and borrowed height arrays alike.
// Store relief values for exact selection, but never the full height grid.
pub(super) struct Survey {
    k: usize,
    p: f64,
    rows: usize,
    suffix: Vec<Range>,
    prefix: Vec<Range>,
    row: Vec<Range>,
    scratch: Vec<Range>,
    values: Vec<f64>,
    missing: bool,
}
impl Survey {
    pub(super) fn new(h: usize, w: usize, k: usize, p: f64) -> Result<Self, &'static str> {
        if k == 0 || k > h.min(w) {
            return Err("window shape cannot be larger than input array shape");
        }
        if !(0.0..=100.).contains(&p) {
            return Err("Percentiles must be in the range [0, 100]");
        }
        Ok(Self {
            k,
            p,
            rows: 0,
            suffix: vec![Range::EMPTY; w * (k - 1)],
            prefix: vec![Range::EMPTY; w],
            row: vec![Range::EMPTY; w],
            scratch: vec![Range::EMPTY; k],
            values: Vec::with_capacity((w - k + 1) * (h - k + 1)),
            missing: false,
        })
    }

    pub(super) fn push(&mut self, at: impl Fn(usize) -> f64) {
        if self.missing {
            return;
        }
        let k = self.k;
        let w = self.row.len();
        let offset = self.rows % k;
        self.rows += 1;
        for (x, cell) in self.row.iter_mut().enumerate() {
            let v = at(x);
            if v.is_nan() {
                self.missing = true;
                return;
            }
            *cell = Range::sample(v);
        }

        // A suffix starting at offset was last used by the window ending
        // one row ago. Reuse that slot for this band's raw row. The first
        // row contributes only to the prefix, never to a crossing window.
        let (used, pending) = self.suffix.split_at_mut(offset * w);
        if offset == 0 {
            self.prefix.copy_from_slice(&self.row);
        } else {
            used[(offset - 1) * w..].copy_from_slice(&self.row);
            for (acc, &cell) in self.prefix.iter_mut().zip(&self.row) {
                *acc = acc.join(cell);
            }
        }

        if offset + 1 == k {
            horizontal(&self.prefix, k, &mut self.scratch, &mut self.values);
            self.row.fill(Range::EMPTY);
            for cells in used.chunks_exact_mut(w).rev() {
                for (acc, cell) in self.row.iter_mut().zip(cells) {
                    *acc = acc.join(*cell);
                    *cell = *acc;
                }
            }
        } else if self.rows > k {
            for (x, cell) in self.row.iter_mut().enumerate() {
                *cell = pending[x].join(self.prefix[x]);
            }
            horizontal(&self.row, k, &mut self.scratch, &mut self.values);
        }
    }

    pub(super) fn finish(mut self) -> f64 {
        let values = &mut self.values;
        if self.missing || values.iter().any(|v| v.is_nan()) {
            return f64::NAN;
        }
        // NumPy considers the next sample even at weight zero (e.g. infinity).
        // Select one rank and scan the smaller partition for its neighbour.
        let index = (self.p / 100.) * (values.len() - 1) as f64;
        let rank = index.floor() as usize;
        let (a, b) = if rank < values.len() / 2 {
            let (lower, b, _) = values.select_nth_unstable_by(rank + 1, f64::total_cmp);
            (lower.iter().copied().fold(f64::NEG_INFINITY, f64::max), *b)
        } else {
            let (_, a, upper) = values.select_nth_unstable_by(rank, f64::total_cmp);
            let b = if upper.is_empty() {
                *a
            } else {
                upper.iter().copied().fold(f64::INFINITY, f64::min)
            };
            (*a, b)
        };
        let t = index.fract();
        if t < 0.5 {
            a + (b - a) * t
        } else {
            b - (b - a) * (1. - t)
        }
    }
}

pub fn percentile(
    h: usize,
    w: usize,
    k: usize,
    p: f64,
    at: impl Fn(usize, usize) -> f64,
) -> Result<f64, &'static str> {
    let mut survey = Survey::new(h, w, k, p)?;
    for y in 0..h {
        survey.push(|x| at(y, x));
    }
    Ok(survey.finish())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn matches_brute_force_through_partial_bands() {
        for (h, w) in [(1, 1), (7, 5), (8, 8), (19, 17), (31, 53)] {
            let read = |y: usize, x: usize| ((x * 119 + y * 13 + x * y * 37) % 101) as f64 - 70.;
            for k in 1..=h.min(w) {
                let mut want = Vec::new();
                for y in 0..=h - k {
                    for x in 0..=w - k {
                        let mut r = Range::EMPTY;
                        for i in y..y + k {
                            for j in x..x + k {
                                r = r.join(Range::sample(read(i, j)));
                            }
                        }
                        want.push(r.hi - r.lo);
                    }
                }
                want.sort_by(f64::total_cmp);
                for p in [0., 17., 50., 95., 100.] {
                    let index = (p / 100.) * (want.len() - 1) as f64;
                    let a = want[index.floor() as usize];
                    let b = want[index.ceil() as usize];
                    let t = index.fract();
                    let expected = if t < 0.5 {
                        a + (b - a) * t
                    } else {
                        b - (b - a) * (1. - t)
                    };
                    assert_eq!(percentile(h, w, k, p, read), Ok(expected));
                }
            }
        }
    }

    #[test]
    fn invalid_inputs_and_missing_samples() {
        assert!(percentile(1, 2, 3, 95., |_, _| 0.).is_err());
        assert!(percentile(2, 2, 1, 101., |_, _| 0.).is_err());
        let got = percentile(5, 5, 3, 95., |i, j| if i + j == 8 { f64::NAN } else { 0. }).unwrap();
        assert!(got.is_nan());
    }

    #[test]
    fn reads_each_height_once_in_row_order() {
        let n = std::cell::Cell::new(0);
        let p = percentile(11, 7, 4, 95., |y, x| {
            let i = y * 7 + x;
            assert_eq!(i, n.get());
            n.set(i + 1);
            i as f64
        });
        assert_eq!(p, Ok(24.));
        assert_eq!(n.get(), 77);
    }

    #[test]
    fn adjacent_infinity_at_integral_rank() {
        let read = |_: usize, x: usize| [0., 1., 2., f64::INFINITY][x];
        assert_eq!(percentile(2, 4, 2, 0., read), Ok(1.));
        assert!(percentile(2, 4, 2, 50., read).unwrap().is_nan());
    }
}
