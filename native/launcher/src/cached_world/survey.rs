//! Frozen source classification for a pinned, ground-filtered survey.
//! None requires the provider's lidar probe. Some(0) keeps raw heights.
const ROOTS: &[u8; 512] = include_bytes!(concat!(env!("OUT_DIR"), "/class-roots.bin"));
const NODES: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/class-nodes.bin"));
const LEAVES: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/class-leaves.bin"));
const ROUNDS: &[u8; 1024] = include_bytes!(concat!(env!("OUT_DIR"), "/survey-rounds.bin"));

pub(super) fn radius(y: i64) -> Option<u8> {
    ROUNDS.get(usize::try_from(y).ok()?).copied()
}

fn leaf(x: usize, y: usize) -> &'static [u8] {
    fn id(bytes: &[u8], index: usize) -> usize {
        u16::from_le_bytes([bytes[2 * index], bytes[2 * index + 1]]) as usize
    }
    let mut block = id(ROOTS, (y >> 8) * 16 + (x >> 8));
    // A root covers 256 x 256 cells. Six child lookups select the
    // 4 x 4 leaf. Its last two bits per axis select a single class.
    for bit in (2..8).rev() {
        let quadrant = ((y >> bit) & 1) * 2 + ((x >> bit) & 1);
        block = id(NODES, 4 * block + quadrant);
    }
    &LEAVES[4 * block..4 * block + 4]
}

pub(super) fn class12(x: i64, y: i64) -> Option<u8> {
    if !(0..4096).contains(&x) || !(0..4096).contains(&y) {
        return None;
    }
    let (x, y) = (x as usize, y as usize);
    Some((leaf(x, y)[y % 4] >> (2 * (x % 4))) & 3)
}

pub(super) fn rounds(x: i64, y: i64) -> Option<u8> {
    if !(0..1024).contains(&x) || !(0..1024).contains(&y) {
        return None;
    }
    let class = class12(4 * x + 2, 4 * y + 2)?;
    match class {
        1 => Some(0),
        2 | 3 => Some(ROUNDS[y as usize]),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    #[test]
    fn every_packed_leaf_matches_the_release() {
        let mut digest = Sha256::new();
        for y in (0..4096).step_by(4) {
            let mut rows = [[0; 1024]; 4];
            for x in 0..1024 {
                for (row, &byte) in rows.iter_mut().zip(leaf(4 * x, y)) {
                    row[x] = byte;
                }
            }
            for row in rows {
                digest.update(row);
            }
        }
        assert_eq!(
            format!("{:x}", digest.finalize()),
            "4e0aa8c2e2cb16fcf0f78fd602d35c7e62d505df2340b8f7e33db5e2218f3fca"
        );
        assert_eq!(class12(4096, 0), None);
        assert_eq!(class12(0, -1), None);
        assert_eq!(class12(177 * 4 + 2, 414 * 4 + 2), Some(1));
        assert_eq!(class12(175 * 4 + 2, 414 * 4 + 2), Some(3));
    }
    #[test]
    fn every_decision_matches_dev_class12_and_hole_radius() {
        let mut digest = Sha256::new();
        for y in 0..1024 {
            let row: [u8; 1024] = std::array::from_fn(|x| rounds(x as i64, y).unwrap_or(255));
            digest.update(row);
        }
        assert_eq!(
            format!("{:x}", digest.finalize()),
            "82f1dafd268153c759ed63c12482c835fe47349f48e4139cf16d15ab5533a25b"
        );
        assert_eq!(
            format!("{:x}", Sha256::digest(ROUNDS)),
            "aa12df92e4194de2caa1dd431ae3ceb6b1f0d893f59c40081ef4dcd70af0648c"
        );
        assert_eq!(rounds(302, 384), Some(10));
        assert_eq!(rounds(846, 399), Some(0));
        assert_eq!(rounds(512, 512), None);
        assert_eq!(rounds(-1, 0), None);
        assert_eq!(rounds(0, 1024), None);
    }
}
