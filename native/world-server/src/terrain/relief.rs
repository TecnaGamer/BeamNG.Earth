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

pub fn percentile(
    h: usize,
    w: usize,
    k: usize,
    p: f64,
    at: impl Fn(usize, usize) -> f64,
) -> Result<f64, &'static str> {
    if k == 0 || k > h.min(w) {
        return Err("window shape cannot be larger than input array shape");
    }
    if !(0.0..=100.).contains(&p) {
        return Err("Percentiles must be in the range [0, 100]");
    }
    let mut values = Vec::with_capacity((w - k + 1) * (h - k + 1));
    let mut suffix = vec![Range::EMPTY; w * k];
    let mut prefix = vec![Range::EMPTY; w];
    let mut row = vec![Range::EMPTY; w];
    let mut scratch = vec![Range::EMPTY; k];
    for top in (0..=h - k).step_by(k) {
        row.fill(Range::EMPTY);
        for j in (0..k).rev() {
            let dest = &mut suffix[j * w..(j + 1) * w];
            for x in 0..w {
                let v = at(top + j, x);
                if v.is_nan() {
                    return Ok(f64::NAN);
                }
                row[x] = row[x].join(Range::sample(v));
                dest[x] = row[x];
            }
        }
        prefix.fill(Range::EMPTY);
        for j in 0..k.min(h - k - top + 1) {
            let bottom = &suffix[j * w..(j + 1) * w];
            if j != 0 {
                for x in 0..w {
                    let v = at(top + k + j - 1, x);
                    if v.is_nan() {
                        return Ok(f64::NAN);
                    }
                    prefix[x] = prefix[x].join(Range::sample(v));
                    row[x] = bottom[x].join(prefix[x]);
                }
            }
            horizontal(&row, k, &mut scratch, &mut values);
        }
    }
    if values.iter().any(|v| v.is_nan()) {
        return Ok(f64::NAN);
    }
    // NumPy's default linear interpolation switches ends at the midpoint.
    // Select just the two adjacent ranks instead of sorting every window.
    let index = (p / 100.) * (values.len() - 1) as f64;
    // NumPy still considers the next sample at integral ranks. This
    // matters when the adjacent relief is infinite, even at weight zero.
    let rank = index.floor() as usize;
    let next = (rank + 1).min(values.len() - 1);
    let (lower, b, _) = values.select_nth_unstable_by(next, f64::total_cmp);
    let t = index.fract();
    let a = if rank == next {
        *b
    } else {
        lower.iter().copied().fold(f64::NEG_INFINITY, f64::max)
    };
    Ok(if t < 0.5 {
        a + (*b - a) * t
    } else {
        *b - (*b - a) * (1. - t)
    })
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
}
