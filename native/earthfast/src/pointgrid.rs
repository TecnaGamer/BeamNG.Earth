//! Points in square bins, for kernels that ask for the points near many small boxes (a tunnel's segments over a terrain
//! block): only the points inside the box asked for at the start are kept, so the work follows what lies there and not the
//! block (over_tunnel sorted a block's million points for every tunnel of the map cell, 0.1 s each). Pure.

/// (points per bin, about)
const PER_BIN: usize = 16;
/// (bins along an axis at most)
const BINS_MAX: usize = 1024;

/// A box: least east, least north, greatest east, greatest north (its edges are in it).
pub type Box4 = [f64; 4];

pub struct PointGrid {
    at: [f64; 2],
    per: [f64; 2],
    side: usize,
    start: Vec<u32>,
    idx: Vec<u32>,
}

/// The bin of v along an axis: never falling as v grows, whatever the rounding, so the bins of a box's two edges hold
/// the bins of every point between them.
#[inline]
fn bin(v: f64, at: f64, per: f64, side: usize) -> usize {
    (((v - at) * per) as usize).min(side - 1)       // (as: under 0 and NaN 0)
}

impl PointGrid {
    /// The finite points (e, n) in the box, or None: none is.
    pub fn new(e: &[f64], n: &[f64], within: Box4) -> Option<Self> {
        assert!(e.len() == n.len() && e.len() < u32::MAX as usize);
        let [x0, y0, x1, y1] = within;
        let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
        let mut took: Vec<u32> = Vec::new();
        for (i, (&x, &y)) in e.iter().zip(n).enumerate() {
            if x >= x0 && x <= x1 && y >= y0 && y <= y1 && x.is_finite() && y.is_finite() {
                took.push(i as u32);
                lo = [lo[0].min(x), lo[1].min(y)];
                hi = [hi[0].max(x), hi[1].max(y)];
            }
        }
        if took.is_empty() {
            return None;
        }
        let side = (((took.len() / PER_BIN) as f64).sqrt() as usize).clamp(1, BINS_MAX);
        let per = [0, 1].map(|k| if hi[k] > lo[k] { side as f64 / (hi[k] - lo[k]) } else { 0.0 });
        let of = |i: u32| bin(n[i as usize], lo[1], per[1], side) * side + bin(e[i as usize], lo[0], per[0], side);
        let mut start = vec![0u32; side * side + 1];
        for &i in &took {
            start[of(i) + 1] += 1;
        }
        for k in 1..start.len() {
            start[k] += start[k - 1];
        }
        let mut next = start.clone();
        let mut idx = vec![0u32; took.len()];
        for &i in &took {
            let b = of(i);
            idx[next[b] as usize] = i;
            next[b] += 1;
        }
        Some(PointGrid { at: lo, per, side, start, idx })
    }

    /// f(i) for every kept point i in the box, and for some near it: the caller tests them itself.
    #[inline]
    pub fn near(&self, [x0, y0, x1, y1]: Box4, mut f: impl FnMut(usize)) {
        if !(x0 <= x1 && y0 <= y1) {
            return;
        }
        let (c0, c1) = (bin(x0, self.at[0], self.per[0], self.side), bin(x1, self.at[0], self.per[0], self.side));
        let (r0, r1) = (bin(y0, self.at[1], self.per[1], self.side), bin(y1, self.at[1], self.per[1], self.side));
        for r in r0..=r1 {
            let (a, b) = (self.start[r * self.side + c0], self.start[r * self.side + c1 + 1]);
            for &i in &self.idx[a as usize..b as usize] {
                f(i as usize);
            }
        }
    }
}
