//! BC7 mode 6, 16 bytes per block. Endpoints lie on the main axis of the
//! RGBA covariance. Project indices onto the quantised endpoints.
use crate::par;

const WEIGHTS: [u8; 16] = [0, 4, 9, 13, 17, 21, 26, 30, 34, 38, 43, 47, 51, 55, 60, 64];

// Midpoints of successive weights are integers or half-integers. Index
// by ceil(2 * projection) to preserve the lower weight on exact ties.
const NEAREST: [u8; 129] = {
    let mut table = [0; 129];
    let mut i = 0;
    let mut w = 0;
    while i < table.len() {
        if w < 15 && i > (WEIGHTS[w] + WEIGHTS[w + 1]) as usize {
            w += 1;
        }
        table[i] = w as u8;
        i += 1;
    }
    table
};
fn nearest(f: f64) -> u8 {
    NEAREST[((2.0 * f).ceil() as usize).min(128)]
}

fn bc7_quantise(e: [f64; 4], opaque: bool) -> ([i32; 4], i32) {
    if opaque {
        // Opaque endpoints always use p = 1, so there is no choice to score.
        let mut q = [127; 4];
        for c in 0..3 {
            q[c] = ((e[c] - 1.0) / 2.0).round_ties_even().clamp(0.0, 127.0) as i32;
        }
        return (q, 1);
    }
    let mut best_q = [0i32; 4];
    let mut best_p = 0;
    let mut best_err = f64::INFINITY;
    for p in 0..2 {
        let mut q = [0i32; 4];
        let mut err = 0.0;
        for c in 0..4 {
            q[c] = ((e[c] - p as f64) / 2.0)
                .round_ties_even()
                .clamp(0.0, 127.0) as i32;
            err += (((q[c] << 1) | p) as f64 - e[c]).abs();
        }
        if err < best_err {
            best_q = q;
            best_p = p;
            best_err = err;
        }
    }
    (best_q, best_p)
}

fn bc7_block(t: &[[i32; 4]; 16]) -> [u8; 16] {
    let mut mean = [0f64; 4];
    for k in 0..16 {
        for c in 0..4 {
            mean[c] += t[k][c] as f64;
        }
    }
    for c in 0..4 {
        mean[c] /= 16.0;
    }
    let mut d = [[0f64; 4]; 16];
    for k in 0..16 {
        for c in 0..4 {
            d[k][c] = t[k][c] as f64 - mean[c];
        }
    }
    let mut cov = [[0f64; 4]; 4];
    for i in 0..4 {
        for j in 0..4 {
            let mut s = 0.0;
            for k in 0..16 {
                s += d[k][i] * d[k][j];
            }
            cov[i][j] = s;
        }
    }
    let mut v = [0f64; 4];
    let mut m = 0;
    for i in 1..4 {
        if cov[i][i] > cov[m][m] {
            m = i;
        }
    }
    v[m] = 1.0;
    for _ in 0..4 {
        let mut w = [0f64; 4];
        for i in 0..4 {
            for j in 0..4 {
                w[i] += cov[i][j] * v[j];
            }
        }
        let n = (w[0] * w[0] + w[1] * w[1] + w[2] * w[2] + w[3] * w[3])
            .sqrt()
            .max(1e-9);
        for i in 0..4 {
            v[i] = w[i] / n;
        }
    }
    let (mut pmin, mut pmax) = (f64::INFINITY, f64::NEG_INFINITY);
    for k in 0..16 {
        let p = d[k][0] * v[0] + d[k][1] * v[1] + d[k][2] * v[2] + d[k][3] * v[3];
        pmin = pmin.min(p);
        pmax = pmax.max(p);
    }
    let opaque = t.iter().all(|x| x[3] == 255);
    let mut lo = [0f64; 4];
    let mut hi = [0f64; 4];
    for c in 0..4 {
        lo[c] = (mean[c] + v[c] * pmin).clamp(0.0, 255.0);
        hi[c] = (mean[c] + v[c] * pmax).clamp(0.0, 255.0);
    }
    let (mut q0, mut p0) = bc7_quantise(lo, opaque);
    let (mut q1, mut p1) = bc7_quantise(hi, opaque);
    let mut e0 = [0i32; 4];
    let mut e1 = [0i32; 4];
    for c in 0..4 {
        e0[c] = (q0[c] << 1) | p0;
        e1[c] = (q1[c] << 1) | p1;
    }
    let mut axis = [0f64; 4];
    let mut den = 0.0;
    for c in 0..4 {
        axis[c] = (e1[c] - e0[c]) as f64;
        den += axis[c] * axis[c];
    }
    let den = den.max(1e-9);
    let mut idx = [0u8; 16];
    for k in 0..16 {
        let mut dot = 0.0;
        for c in 0..4 {
            dot += (t[k][c] - e0[c]) as f64 * axis[c];
        }
        let f = dot / den * 64.0;
        idx[k] = nearest(f);
    }
    if idx[0] >= 8 {
        std::mem::swap(&mut q0, &mut q1);
        std::mem::swap(&mut p0, &mut p1);
        for k in 0..16 {
            idx[k] = 15 - idx[k];
        }
    }
    let mut bits: u128 = 1 << 6;
    let mut pos = 7;
    let mut put = |v: u128, n: u32, pos: &mut u32| {
        bits |= v << *pos;
        *pos += n;
    };
    for c in 0..4 {
        put(q0[c] as u128, 7, &mut pos);
        put(q1[c] as u128, 7, &mut pos);
    }
    put(p0 as u128, 1, &mut pos);
    put(p1 as u128, 1, &mut pos);
    put(idx[0] as u128, 3, &mut pos);
    for k in 1..16 {
        put(idx[k] as u128, 4, &mut pos);
    }
    bits.to_le_bytes()
}

pub(crate) const HEADER_LEN: usize = 148;

/// Terrain always sets COMPLEX and MIPMAP, even for one level. DX10, 2D, one array element.
pub(crate) fn header(w: u32, h: u32, levels: u32, dxgi: u32) -> Option<[u8; HEADER_LEN]> {
    let linear = w
        .div_ceil(4)
        .max(1)
        .checked_mul(h.div_ceil(4).max(1))?
        .checked_mul(16)?;
    let mut words = [0u32; 37];
    words[..8].copy_from_slice(&[
        u32::from_le_bytes(*b"DDS "),
        124,
        0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | 0x80000,
        h,
        w,
        linear,
        1,
        levels,
    ]);
    words[19..22].copy_from_slice(&[32, 4, u32::from_le_bytes(*b"DX10")]);
    words[27] = 0x401008;
    words[32..].copy_from_slice(&[dxgi, 3, 0, 1, 0]);
    let mut bytes = [0; HEADER_LEN];
    for (chunk, word) in bytes.chunks_exact_mut(4).zip(words) {
        chunk.copy_from_slice(&word.to_le_bytes());
    }
    Some(bytes)
}

pub(super) fn size(w: usize, h: usize) -> Option<usize> {
    w.div_ceil(4).checked_mul(h.div_ceil(4))?.checked_mul(16)
}

/// Fill a consecutive run of block rows in the final output. The last
/// block repeats edge pixels when a dimension is not a multiple of four.
pub(super) fn encode(
    src: &[u8],
    w: usize,
    h: usize,
    channels: usize,
    first_row: usize,
    dst: &mut [u8],
) {
    let threads = par::threads_for(dst.len() / 16, 2048);
    par::rows(dst, w.div_ceil(4) * 16, threads, |row, out| {
        let mut t = [[255i32; 4]; 16];
        for (bx, block) in out.chunks_exact_mut(16).enumerate() {
            for yy in 0..4 {
                let y = ((row + first_row) * 4 + yy).min(h - 1);
                for xx in 0..4 {
                    let x = (bx * 4 + xx).min(w - 1);
                    let at = (y * w + x) * channels;
                    let p = &mut t[yy * 4 + xx];
                    p[0] = src[at] as i32;
                    p[1] = src[at + 1] as i32;
                    p[2] = src[at + 2] as i32;
                    if channels == 4 {
                        p[3] = src[at + 3] as i32;
                    }
                }
            }
            block.copy_from_slice(&bc7_block(&t));
        }
    });
}

/// Decode the mode-6 layout written by our encoders. The first index has
/// three bits because the anchor fixes the ordering of the endpoints.
pub(super) fn decode(src: &[u8], w: usize, h: usize) -> Vec<u8> {
    let mut out = vec![0; w * h * 4];
    let blocks = w.div_ceil(4);
    for (i, block) in src.chunks_exact(16).enumerate() {
        let bits = u128::from_le_bytes(block.try_into().unwrap());
        let mut endpoints = [[0u32; 4]; 2];
        for (j, e) in endpoints.iter_mut().enumerate() {
            let p = ((bits >> (63 + j)) & 1) as u32;
            for (c, channel) in e.iter_mut().enumerate() {
                *channel = (((bits >> (7 + 14 * c + 7 * j)) & 127) as u32) * 2 + p;
            }
        }
        let x0 = i % blocks * 4;
        let y0 = i / blocks * 4;
        for y in 0..(h - y0).min(4) {
            for x in 0..(w - x0).min(4) {
                let k = y * 4 + x;
                let index = if k == 0 {
                    (bits >> 65) & 7
                } else {
                    (bits >> (64 + k * 4)) & 15
                };
                let weight = WEIGHTS[index as usize] as u32;
                let offset = ((y0 + y) * w + x0 + x) * 4;
                for c in 0..4 {
                    out[offset + c] =
                        ((endpoints[0][c] * (64 - weight) + endpoints[1][c] * weight + 32) >> 6)
                            as u8;
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn thresholds_match_the_ordered_search() {
        for i in 0..=128 {
            let mid = i as f64 / 2.0;
            for f in [
                mid.next_down(),
                mid,
                mid.next_up(),
                mid + 0.25,
                mid - 200.0,
                mid + 200.0,
            ] {
                let expected = WEIGHTS
                    .iter()
                    .enumerate()
                    .min_by(|(_, a), (_, b)| {
                        (f - **a as f64).abs().total_cmp(&(f - **b as f64).abs())
                    })
                    .unwrap()
                    .0;
                assert_eq!(nearest(f), expected as u8, "{f}");
            }
        }
    }
    #[test]
    fn rounded_sizes_and_large_inputs() {
        assert_eq!(size(7, 5), Some(64));
        assert!(size(usize::MAX, usize::MAX).is_none());
        assert!(header(u32::MAX, u32::MAX, 1, 99).is_none());
        assert_eq!(
            &header(1, 1, 1, 98).unwrap()[108..112],
            &0x401008u32.to_le_bytes()
        );
    }
}
