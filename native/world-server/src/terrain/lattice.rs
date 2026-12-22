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
}
