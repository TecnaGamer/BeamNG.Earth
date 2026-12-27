//! BNGI v1. Zoom bitmaps are individually rounded up to whole bytes.
//! The first k+2 grids each take one byte. Subsequent sizes are 2, 8, 32, ...
pub(super) const HEAD: usize = 8;
pub(super) const MAX_ZOOM: u8 = 20;

// Count the bytes before level z (or through the index for z=max_zoom+1).
pub(super) fn offset(k: u8, z: u8) -> u64 {
    debug_assert!(z <= MAX_ZOOM + 1);
    let small = z.min(k.saturating_add(2));
    HEAD as u64 + u64::from(small) + 2 * ((1u64 << (2 * (z - small))) - 1) / 3
}

pub(super) fn grid(k: u8, z: u8) -> (u64, u64) {
    debug_assert!(z <= MAX_ZOOM);
    (offset(k, z), 1 << z.saturating_sub(k))
}

pub(super) fn bit((off, side): (u64, u64), x: i64, y: i64) -> Option<(u64, u8)> {
    let (x, y) = (x as u64, y as u64);
    if x >= side || y >= side {
        return None;
    }
    let i = y * side + x;
    Some((off + (i >> 3), 1 << (i & 7)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn byte_alignment_and_last_bit() {
        for k in 0..=u8::MAX {
            let mut off = 8;
            for z in 0..=MAX_ZOOM {
                let side = 1u64 << z.saturating_sub(k);
                let layout = grid(k, z);
                assert_eq!(layout, (off, side));
                assert_eq!(bit(layout, 0, 0), Some((off, 1)));
                assert_eq!(bit(layout, -1, 0), None);
                assert_eq!(bit(layout, 0, side as i64), None);
                off += (side * side).div_ceil(8);
                let last = side as i64 - 1;
                assert_eq!(
                    bit(layout, last, last),
                    Some((off - 1, 1 << ((side * side - 1) & 7)))
                );
            }
            assert_eq!(offset(k, MAX_ZOOM + 1), off);
        }
    }
}
