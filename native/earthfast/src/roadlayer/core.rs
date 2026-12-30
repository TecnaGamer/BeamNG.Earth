//! Fixed columns and contiguous byte ranges of a version 2 road layer.
pub const FEATURES: [&str; 9] = [
    "ids",
    "kind",
    "part_off",
    "ring_off",
    "coord_off",
    "lonlat",
    "en",
    "own",
    "clipped",
];
pub const RULES: [&str; 4] = ["feature", "value", "start", "end"];

// Never let a malformed shape or offset wrap back into the frame. A
// zero-length dimension makes the whole column empty, including its tail.
pub fn count(shape: &[usize], width: usize, offset: usize, len: usize) -> Option<usize> {
    let n = if shape.contains(&0) {
        0
    } else {
        shape.iter().try_fold(1usize, |a, &b| a.checked_mul(b))?
    };
    (n.checked_mul(width)? <= len.checked_sub(offset)?).then_some(n)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scalar_empty_and_full_columns() {
        assert_eq!(count(&[], 8, 8, 16), Some(1));
        assert_eq!(count(&[0, 3], 8, 16, 16), Some(0));
        assert_eq!(count(&[2, 3], 4, 8, 32), Some(6));
    }
    #[test]
    fn truncation_and_wrap_are_rejected() {
        assert_eq!(count(&[3, 2], 4, 9, 32), None);
        assert_eq!(count(&[0], 8, 33, 32), None);
        assert_eq!(count(&[usize::MAX, 2], 1, 0, 100), None);
        assert_eq!(count(&[usize::MAX], 8, 1, 100), None);
    }
}
