//! XXH64 used by the game for terrain cache filenames. The input is the
//! concatenated UTF-8 VFS paths in channel order, with no separators.
use std::num::Wrapping as W;

const P1: W<u64> = W(11400714785074694791);
const P2: W<u64> = W(14029467366897019727);
const P3: W<u64> = W(1609587929392839161);
const P4: W<u64> = W(9650029242287828579);
const P5: W<u64> = W(2870177450012600261);

fn word(bytes: &[u8]) -> W<u64> {
    W(u64::from_le_bytes(bytes.try_into().unwrap()))
}

fn round(acc: W<u64>, value: W<u64>) -> W<u64> {
    W((acc + value * P2).0.rotate_left(31)) * P1
}

pub(super) fn hash(data: &[u8], seed: u64) -> u64 {
    let seed = W(seed);
    let mut stripes = data.chunks_exact(32);
    let mut h = if data.len() < 32 {
        seed + P5
    } else {
        let mut lanes = [seed + P1 + P2, seed + P2, seed, seed - P1];
        for stripe in &mut stripes {
            for (lane, bytes) in lanes.iter_mut().zip(stripe.chunks_exact(8)) {
                *lane = round(*lane, word(bytes));
            }
        }
        let mut v = W(0);
        for (lane, shift) in lanes.into_iter().zip([1, 7, 12, 18]) {
            v += W(lane.0.rotate_left(shift));
        }
        for lane in lanes {
            v = (v ^ round(W(0), lane)) * P1 + P4;
        }
        v
    };
    h += W(data.len() as u64);
    let mut words = stripes.remainder().chunks_exact(8);
    for bytes in &mut words {
        h ^= round(W(0), word(bytes));
        h = W(h.0.rotate_left(27)) * P1 + P4;
    }
    let mut tail = words.remainder();
    if let Some((four, rest)) = tail.split_first_chunk::<4>() {
        h ^= W(u32::from_le_bytes(*four) as u64) * P1;
        h = W(h.0.rotate_left(23)) * P2 + P3;
        tail = rest;
    }
    for &byte in tail {
        h ^= W(byte as u64) * P5;
        h = W(h.0.rotate_left(11)) * P1;
    }
    h = (h ^ (h >> 33)) * P2;
    h = (h ^ (h >> 29)) * P3;
    (h ^ (h >> 32)).0
}

pub(super) fn key(paths: &[&str]) -> String {
    let joined = paths.concat();
    format!("{:016x}", hash(joined.as_bytes(), 0))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stripe_and_tail_boundaries() {
        let data: Vec<u8> = (0..255).collect();
        for (n, expected) in [
            (0, 0xef46db3751d8e999),
            (1, 0xe934a84adb052768),
            (4, 0xffced8604453cc1e),
            (8, 0x884a173614b81b8d),
            (31, 0xc346d2b59b4d8ee1),
            (32, 0xcbf59c5116ff32b4),
            (33, 0x0c535d1acafb8ead),
            (65, 0xc31eb63b2ae4465b),
            (255, 0x0f7d97507caad693),
        ] {
            assert_eq!(hash(&data[..n], 0), expected);
        }
        assert_eq!(hash(&data, u64::MAX), 0xeee590888bb50713);
        assert_eq!(key(&["a", "b", "c", "d"]), "de0327b0d25d92cc");
    }
}
