//! Boundaries in the variable-length columns of one cached road cell.
//! The last row always consumes the remainder, as numpy.split does with
//! cumsum(lengths)[:-1]. Keep signed offsets so slicing handles negatives.
#[derive(Default)]
pub struct Rows {
    ends: std::vec::IntoIter<isize>,
    start: isize,
}

impl Rows {
    pub fn new(lengths: impl ExactSizeIterator<Item = i64>) -> Self {
        let mut sum = 0i64;
        let mut ends = Vec::with_capacity(lengths.len());
        for length in lengths {
            // np.cumsum on int64 wraps even when the source is damaged.
            sum = sum.wrapping_add(length);
            ends.push(sum as isize);
        }
        if let Some(last) = ends.last_mut() {
            *last = isize::MAX;
        }
        Self {
            ends: ends.into_iter(),
            start: 0,
        }
    }
    pub fn len(&self) -> usize {
        self.ends.len()
    }
    pub fn next(&mut self) -> Option<(isize, isize)> {
        let end = self.ends.next()?;
        let start = std::mem::replace(&mut self.start, end);
        Some((start, end))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn empty_rows_keep_their_place() {
        let mut r = Rows::new([0, 5, 0, 1].into_iter());
        assert_eq!(r.next(), Some((0, 0)));
        assert_eq!(r.next(), Some((0, 5)));
        assert_eq!(r.next(), Some((5, 5)));
        assert_eq!(r.next(), Some((5, isize::MAX)));
        assert_eq!(r.next(), None);
    }
    #[test]
    fn damaged_offsets_cannot_overflow() {
        let mut r = Rows::new([i64::MAX, 1, 4].into_iter());
        assert_eq!(r.next(), Some((0, i64::MAX as isize)));
        assert_eq!(r.next(), Some((i64::MAX as isize, i64::MIN as isize)));
        assert_eq!(r.next(), Some((i64::MIN as isize, isize::MAX)));
    }
}
