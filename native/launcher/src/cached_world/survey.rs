//! Frozen source classification for a pinned, ground-filtered survey.
//! None requires the provider's lidar probe. Some(0) keeps raw heights.
const INDICES: &[u8; 32768] = include_bytes!(concat!(env!("OUT_DIR"), "/survey-index.bin"));
const BLOCKS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/survey-blocks.bin"));
const ROUNDS: &[u8; 1024] = include_bytes!(concat!(env!("OUT_DIR"), "/survey-rounds.bin"));

pub(super) fn radius(y: i64) -> Option<u8> {
    ROUNDS.get(usize::try_from(y).ok()?).copied()
}

pub(super) fn rounds(x: i64, y: i64) -> Option<u8> {
    if !(0..1024).contains(&x) || !(0..1024).contains(&y) {
        return None;
    }
    let x = x as usize;
    let y = y as usize;
    let pos = (y * 16 + x / 64) * 2;
    let id = u16::from_le_bytes([INDICES[pos], INDICES[pos + 1]]) as usize;
    let class = (BLOCKS[id * 16 + (x % 64) / 4] >> (2 * (x % 4))) & 3;
    match class {
        1 => Some(0),
        2 | 3 => Some(ROUNDS[y]),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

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
