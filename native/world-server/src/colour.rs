//! Flight seam filters. Each step returns to the caller at a worker duty-cycle boundary.
use std::sync::Arc;

pub type Shape = (usize, usize, usize);
pub type Mask = Option<Arc<[bool]>>;

pub struct Blur {
    pub shape: Shape,
    data: Vec<f32>,
    cut: Mask,
    sigma: f64,
    iterations: i32,
    pass: i32,
    vertical: bool,
    start: usize,
    factor: f32,
}

impl Blur {
    pub fn new(
        shape: Shape,
        data: Vec<f32>,
        cut: Mask,
        sigma: f64,
        iterations: i32,
    ) -> Result<Self, &'static str> {
        if iterations > 0 && sigma == 0. {
            return Err("sigma is zero");
        }
        let (h, w, c) = shape;
        assert_eq!(data.len(), h * w * c);
        assert!(cut.as_ref().is_none_or(|m| m.len() == h * w));
        Ok(Self {
            shape,
            data,
            cut,
            sigma,
            iterations,
            pass: 0,
            vertical: false,
            start: 0,
            factor: 0.,
        })
    }

    pub fn pending(&self) -> bool {
        self.pass < self.iterations
    }

    // The host paces before each axis AND after every block, including the final block.
    pub fn advance(&mut self) {
        assert!(self.pending());
        let (h, w, c) = self.shape;
        let lines = if self.vertical { w } else { h };
        if self.start == lines {
            if self.vertical {
                self.pass += 1;
            }
            self.vertical = !self.vertical;
            self.start = 0;
            return;
        }
        if self.start == 0 {
            let s =
                self.sigma * 3f64.sqrt() * libm::pow(2., (self.iterations - self.pass - 1) as f64)
                    / (libm::pow(4., self.iterations as f64) - 1.).sqrt();
            self.factor = libm::exp(-2f64.sqrt() / s) as f32;
        }
        let end = (self.start + 64).min(lines);
        // Specialise RGB, paired RGB and paired RGB with a weight channel.
        match c {
            3 => self.block::<3>(end),
            6 => self.block::<6>(end),
            7 => self.block::<7>(end),
            _ => self.block::<0>(end),
        }
        self.start = end;
    }

    fn block<const N: usize>(&mut self, end: usize) {
        let (h, w, c) = self.shape;
        let data = &mut self.data;
        let factor = self.factor;
        let cut = self.cut.as_deref();
        let mut link = |i: usize, j: usize| {
            let f = if cut.is_some_and(|m| m[i] | m[j]) {
                0.
            } else {
                factor
            };
            if N != 0 {
                let pixels = data.as_chunks_mut::<N>().0;
                let prev = pixels[j];
                let dst = &mut pixels[i];
                for k in 0..N {
                    dst[k] += f * (prev[k] - dst[k]);
                }
                return;
            }
            for k in 0..c {
                let v = data[i * c + k];
                data[i * c + k] = v + f * (data[j * c + k] - v);
            }
        };
        if self.vertical {
            // Adjacent columns are independent. Visit them together in memory order.
            for y in 1..h {
                for x in self.start..end {
                    link(y * w + x, (y - 1) * w + x);
                }
            }
            for y in (1..h).rev() {
                for x in self.start..end {
                    link((y - 1) * w + x, y * w + x);
                }
            }
        } else {
            for y in self.start..end {
                for x in 1..w {
                    link(y * w + x, y * w + x - 1);
                }
                for x in (1..w).rev() {
                    link(y * w + x - 1, y * w + x);
                }
            }
        }
    }

    pub fn finish(self) -> Vec<f32> {
        assert!(!self.pending());
        self.data
    }
}

fn log(x: f32) -> f32 {
    libm::log(x as f64) as f32
}

pub struct Ratio {
    pub shape: Shape,
    cut: Mask,
    sigma: f64,
    remaining: usize,
    tau: f32,
    eps: f32,
    usgs: bool,
    weight: Vec<f32>,
    raw: Vec<f32>,
    blur: Option<Blur>,
    result: Option<(Vec<f32>, Option<Vec<f32>>)>,
}

impl Ratio {
    pub fn new(
        shape: Shape,
        cut: Mask,
        weight: Vec<f32>,
        sigma: f64,
        robust: usize,
        tau: f32,
        eps: f32,
        usgs: bool,
    ) -> Self {
        Self {
            shape,
            cut,
            sigma,
            remaining: robust,
            tau,
            eps,
            usgs,
            weight,
            raw: Vec::new(),
            blur: None,
            result: None,
        }
    }
    pub fn done(&self) -> bool {
        self.result.is_some()
    }
    pub fn filtering(&self) -> bool {
        self.blur.is_some()
    }
    pub fn begin(&mut self, u: &[f32], s: &[f32]) -> Result<(), &'static str> {
        let (h, w, _) = self.shape;
        let c = if self.usgs && self.remaining == 0 {
            7
        } else {
            6
        };
        if self.remaining > 0 && self.raw.is_empty() {
            self.raw = u
                .iter()
                .zip(s)
                .map(|(&x, &y)| log(x + self.eps) - log(y + self.eps))
                .collect();
        }
        let mut data = Vec::with_capacity(h * w * c);
        for (i, &v) in self.weight.iter().enumerate() {
            for a in [u, s] {
                for k in 0..3 {
                    data.push(a[3 * i + k] * v);
                }
            }
            if c == 7 {
                data.push(v);
            }
        }
        self.blur = Some(Blur::new((h, w, c), data, self.cut.clone(), self.sigma, 3)?);
        Ok(())
    }
    pub fn advance(&mut self, mut w0: impl Iterator<Item = f32>) {
        let blur = self.blur.as_mut().unwrap();
        blur.advance();
        if blur.pending() {
            return;
        }
        let blur = self.blur.take().unwrap();
        let c = blur.shape.2;
        let eps = self.eps;
        let sm = |b: &[f32], k: usize| log(b[k] + eps * 0.25) - log(b[k + 3] + eps * 0.25);
        if self.remaining == 0 {
            let mut out = Vec::with_capacity(3 * self.weight.len());
            let mut lu = self.usgs.then(|| Vec::with_capacity(out.capacity()));
            for b in blur.data.chunks_exact(c) {
                for k in 0..3 {
                    out.push(sm(b, k));
                    if let Some(a) = &mut lu {
                        a.push(log(b[k] / b[6].max(1e-6) + eps));
                    }
                }
            }
            self.result = Some((out, lu));
        } else {
            // No intermediate sm image. Each residual only contributes to its own weight.
            for (i, b) in blur.data.chunks_exact(c).enumerate() {
                let d = |k: usize| {
                    let e = self.raw[3 * i + k] - sm(b, k);
                    e * e
                };
                let q = ((d(0) + d(1) + d(2)) / 3.).sqrt() / self.tau;
                self.weight[i] = w0.next().unwrap() * libm::exp((-0.5f32 * (q * q)) as f64) as f32;
            }
            self.remaining -= 1;
            if self.remaining == 0 {
                self.raw = Vec::new();
            }
        }
    }
    pub fn finish(self) -> (Vec<f32>, Vec<f32>, Option<Vec<f32>>) {
        let (sm, lu) = self.result.unwrap();
        (sm, self.weight, lu)
    }
}

// A root is the first row-major foreground index, not a pixel offset.
pub struct Components {
    width: usize,
    index: Vec<usize>,
    ys: Vec<i64>,
    xs: Vec<i64>,
    parent: Vec<usize>,
    start: usize,
}

fn root(p: &mut [usize], mut i: usize) -> usize {
    while p[i] != i {
        p[i] = p[p[i]];
        i = p[i];
    }
    i
}

impl Components {
    pub fn new(width: usize, mask: impl Iterator<Item = bool>) -> Self {
        let (mut ys, mut xs) = (Vec::new(), Vec::new());
        let index = mask
            .enumerate()
            .map(|(i, set)| {
                if !set {
                    return usize::MAX;
                }
                let k = ys.len();
                ys.push((i / width) as i64);
                xs.push((i % width) as i64);
                k
            })
            .collect();
        let parent = (0..ys.len()).collect();
        Self {
            width,
            index,
            ys,
            xs,
            parent,
            start: 0,
        }
    }
    pub fn pending(&self) -> bool {
        self.start < self.ys.len()
    }
    pub fn advance(&mut self) {
        let w = self.width;
        let end = (self.start + 4096).min(self.ys.len());
        for i in self.start..end {
            let x = self.xs[i] as usize;
            let p = self.ys[i] as usize * w + x;
            let mut join = |pos| {
                if let Some(&j) = self.index.get(pos) {
                    if j != usize::MAX {
                        let (a, b) = (root(&mut self.parent, i), root(&mut self.parent, j));
                        self.parent[a.max(b)] = a.min(b);
                    }
                }
            };
            if x + 1 < w {
                join(p + 1);
                join(p + w + 1);
            }
            if x > 0 {
                join(p + w - 1);
            }
            join(p + w);
        }
        self.start = end;
    }
    pub fn finish(mut self) -> (Vec<i64>, Vec<i64>, Vec<i64>) {
        let roots = (0..self.parent.len())
            .map(|i| root(&mut self.parent, i) as i64)
            .collect();
        (self.ys, self.xs, roots)
    }
    // Stable counting sort by root. Scanning every cell again for each island was quadratic.
    pub fn groups(mut self) -> (Vec<i64>, Vec<i64>, Vec<(usize, usize, i64)>) {
        drop(self.index);
        let n = self.parent.len();
        let mut ends = vec![0; n];
        for i in 0..n {
            let r = root(&mut self.parent, i);
            self.parent[i] = r;
            ends[r] += 1;
        }
        let mut total = 0;
        for v in &mut ends {
            let count = *v;
            *v = total;
            total += count;
        }
        let (mut ys, mut xs) = (vec![0; n], vec![0; n]);
        for i in 0..n {
            let pos = &mut ends[self.parent[i]];
            ys[*pos] = self.ys[i];
            xs[*pos] = self.xs[i];
            *pos += 1;
        }
        let mut groups = Vec::new();
        let mut start = 0;
        for end in ends {
            if end <= start {
                continue;
            }
            let row_span = ys[end - 1] - ys[start];
            let cols = &xs[start..end];
            let col_span = cols.iter().max().unwrap() - cols.iter().min().unwrap();
            groups.push((start, end, row_span.max(col_span) + 1));
            start = end;
        }
        (ys, xs, groups)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn last_block_has_its_own_boundary() {
        for (h, w, n) in [(0, 0, 2), (3, 0, 3), (64, 64, 4), (65, 129, 7)] {
            let mut b = Blur::new((h, w, 1), vec![1.; h * w], None, 2., 3).unwrap();
            for _ in 0..3 * n {
                assert!(b.pending());
                b.advance();
            }
            assert!(!b.pending());
            assert_eq!(b.finish(), vec![1.; h * w]);
        }
    }
    #[test]
    fn cuts_isolate_both_axes() {
        let mut b = Blur::new(
            (2, 2, 1),
            vec![1., 0., 0., 0.],
            Some(vec![true, false, false, false].into()),
            3.,
            3,
        )
        .unwrap();
        while b.pending() {
            b.advance();
        }
        assert_eq!(b.finish(), vec![1., 0., 0., 0.]);
    }
    #[test]
    fn zero_sigma_only_fails_for_actual_passes() {
        assert!(Blur::new((1, 1, 1), vec![1.], None, 0., 1).is_err());
        assert!(Blur::new((1, 1, 1), vec![1.], None, 0., 0).is_ok());
    }
    #[test]
    fn weight_and_extra_channel() {
        let mut a = Ratio::new((1, 1, 3), None, vec![0.5], 1., 2, 0.25, 0.001, true);
        let mut n = 0;
        while !a.done() {
            a.begin(&[1.; 3], &[1.; 3]).unwrap();
            while a.filtering() {
                a.advance([0.5].into_iter());
            }
            n += 1;
        }
        assert_eq!(n, 3);
        assert_eq!(
            a.finish(),
            (vec![0.; 3], vec![0.5], Some(vec![log(1.001); 3]))
        );
    }
    #[test]
    fn diagonals_and_row_edges() {
        let mut a = Components::new(
            4,
            [true, false, false, true, false, true, false, true].into_iter(),
        );
        a.advance();
        assert_eq!(
            a.groups(),
            (
                vec![0, 1, 0, 1],
                vec![0, 1, 3, 3],
                vec![(0, 2, 2), (2, 4, 2)]
            )
        );
    }
    #[test]
    fn across_blocks() {
        let mut a = Components::new(1, std::iter::repeat_n(true, 4097));
        a.advance();
        assert!(a.pending());
        a.advance();
        assert!(!a.pending());
        assert_eq!(a.finish().2, vec![0; 4097]);
    }
}
