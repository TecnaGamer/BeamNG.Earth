//! All terrain axes start on a shared integer sample lattice.
//! Chunk keys grow east and north, including west of the origin.
#[derive(Clone, Copy)]
pub struct Lattice {
    square: f64,
    chunk: i64,
}
pub type Key = (i64, i64);

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Error {
    Fraction,
    Invalid,
    Overflow,
}

impl Lattice {
    pub fn new(square: f64, chunk: i64) -> Option<Self> {
        (square.is_finite() && square > 0. && chunk > 0).then_some(Self { square, chunk })
    }

    pub fn first(self, center: f64, size: usize) -> Result<i64, Error> {
        let index = (center - size as f64 * self.square / 2.) / self.square;
        if index.is_nan() {
            return Err(Error::Invalid);
        }
        if !(-9223372036854775808.0..9223372036854775808.0).contains(&index) {
            return Err(Error::Overflow);
        }
        if index.fract() != 0. {
            return Err(Error::Fraction);
        }
        Ok(index as i64)
    }

    pub fn axis(self, start: i64, n: usize) -> Result<Vec<f64>, Error> {
        let mut values = Vec::new();
        values.try_reserve_exact(n).map_err(|_| Error::Overflow)?;
        values.extend((0..n).map(|i| start.wrapping_add(i as i64) as f64 * self.square));
        Ok(values)
    }

    /// Only aligned blocks can be assembled from whole cached chunks.
    pub fn chunks(self, (x, y): Key, size: usize) -> Option<Chunks> {
        if x % self.chunk != 0 || y % self.chunk != 0 || !size.is_multiple_of(self.chunk as usize) {
            return None;
        }
        Some(Chunks {
            origin: (x / self.chunk, y / self.chunk),
            side: size / self.chunk as usize,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Chunks {
    pub origin: Key,
    pub side: usize,
}
impl Chunks {
    pub fn entries(self) -> impl Iterator<Item = (usize, usize, Key)> {
        let (x, y) = self.origin;
        (0..self.side).flat_map(move |j| {
            (0..self.side)
                .map(move |i| (i, j, (x.wrapping_add(i as i64), y.wrapping_add(j as i64))))
        })
    }
}

/// The survey keeps 10% headroom. A single block only needs to fit after
/// rounding the base down, with code 65535 reserved.
pub fn quantum_index(
    relief: f64,
    ladder: &[f64],
    step: f64,
    margin: f64,
    survey: bool,
) -> Option<usize> {
    let (span, codes) = if survey {
        (relief * 1.1, 65535.)
    } else {
        (relief, 65534.)
    };
    let need = span + step + margin;
    ladder
        .iter()
        .position(|q| need <= codes * *q)
        .or_else(|| ladder.len().checked_sub(1))
}

/// On a far tile the same global index is converted back to metres,
/// without clipping or subtracting a block-local base.
#[derive(Clone, Copy)]
pub enum Heights {
    Index(f64),
    Snapped(f64),
    Stored { base: f64, scale: f64 },
}

impl Heights {
    /// Keep the common packed grid in a single pass. With AVX LLVM can
    /// lower ties-to-even to packed rounding instead of a call per height.
    pub fn fill<T: Copy + Into<f64>>(self, src: &[T], dst: &mut [f64]) {
        assert_eq!(src.len(), dst.len());
        #[cfg(target_arch = "x86_64")]
        if std::is_x86_feature_detected!("avx") {
            // SAFETY: guarded by the runtime CPU and OS check above.
            return unsafe { self.fill_avx(src, dst) };
        }
        self.fill_portable(src, dst)
    }

    #[cfg(target_arch = "x86_64")]
    #[target_feature(enable = "avx")]
    fn fill_avx<T: Copy + Into<f64>>(self, src: &[T], dst: &mut [f64]) {
        self.fill_portable(src, dst)
    }

    #[inline(always)]
    fn fill_portable<T: Copy + Into<f64>>(self, src: &[T], dst: &mut [f64]) {
        for (&v, out) in src.iter().zip(dst) {
            *out = self.sample(v.into());
        }
    }

    #[inline(always)]
    pub fn sample(self, value: f64) -> f64 {
        match self {
            Self::Index(q) => (value / q).round_ties_even(),
            Self::Snapped(q) => (value / q).round_ties_even() * q,
            Self::Stored { base, scale } => base + value * scale,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn both_resolutions_share_the_same_seams() {
        for floor in [1, 2] {
            let l = Lattice::new(floor as f64, 128 / floor).unwrap();
            let n = 1024 / floor as usize;
            let start = l.first(-128., n).unwrap();
            let b = l.first(0., n).unwrap();
            let a = l.axis(start, n).unwrap();
            let overlap = 128 / floor as usize;
            assert_eq!(&a[overlap..], &l.axis(b, n).unwrap()[..n - overlap]);
            let chunks = l.chunks((start, b), n).unwrap();
            assert_eq!(chunks.origin, (-5, -4));
            assert_eq!(chunks.entries().nth(8), Some((0, 1, (-5, -3))));
            assert_eq!(chunks.entries().last(), Some((7, 7, (2, 3))));
            assert_eq!(l.chunks((start + 1, b), n), None);
            assert_eq!(l.chunks((start, b), n - 1), None);
        }
    }
    #[test]
    fn invalid_centres_are_not_silently_rounded() {
        let l = Lattice::new(1., 128).unwrap();
        assert_eq!(l.first(-0.5, 1024), Err(Error::Fraction));
        assert_eq!(l.first(f64::NAN, 1024), Err(Error::Invalid));
        assert_eq!(l.first(f64::INFINITY, 1024), Err(Error::Overflow));
        assert_eq!(l.first(-0.5, 3), Ok(-2));
        assert_eq!(l.axis(123, 0), Ok(vec![]));
        assert!(Lattice::new(1., 0).is_none());
    }
    #[test]
    fn reserve_and_headroom_are_distinct() {
        let ladder = [1. / 1024., 1. / 512.];
        let pick = |r, s| quantum_index(r, &ladder, 8., 8., s);
        assert_eq!(pick(46., true), Some(1));
        assert_eq!(pick(46., false), Some(0));
        let edge = 65534. / 1024. - 16.;
        assert_eq!(pick(edge, false), Some(0));
        assert_eq!(pick(edge.next_up(), false), Some(1));
        assert_eq!(pick(f64::NAN, true), Some(1));
        assert_eq!(quantum_index(0., &[], 8., 8., false), None);
    }

    #[test]
    fn signed_global_indices_and_stored_metres() {
        let q = 1. / 256.;
        for (v, i) in [
            (-1.5, -2.),
            (-0.5, -0.),
            (0.5, 0.),
            (2.5, 2.),
            (65536.5, 65536.),
        ] {
            assert_eq!(Heights::Index(q).sample(v * q).to_bits(), f64::to_bits(i));
            assert_eq!(
                Heights::Snapped(q).sample(v * q).to_bits(),
                (i * q).to_bits()
            );
        }
        let decoder = Heights::Stored {
            base: -8.,
            scale: q,
        };
        assert_eq!(decoder.sample(0.), -8.);
        assert_eq!(decoder.sample(65535.), 248. - q);
    }

    #[test]
    fn packed_and_portable_paths_agree_including_the_tail() {
        let values = [-0.0, -3.5, 1.5, 0.5, -0.5, 5.5, 65535., 1.25, f64::INFINITY];
        for op in [
            Heights::Index(0.7),
            Heights::Snapped(1.),
            Heights::Stored {
                base: -8.,
                scale: 1. / 256.,
            },
        ] {
            let mut packed = [0.; 9];
            let mut portable = [0.; 9];
            op.fill(&values, &mut packed);
            op.fill_portable(&values, &mut portable);
            assert_eq!(packed.map(f64::to_bits), portable.map(f64::to_bits));
        }
    }
}
