//! Find the bottom-right corners of solid squares with consecutive
//! vertical and horizontal runs. Each corner covers a rectangle expanded
//! by the JPEG fringe. Only the latest qualifying row per column matters.
pub(super) fn mask<T: Copy + PartialOrd>(
    pixels: &[T],
    w: usize,
    h: usize,
    c: usize,
    limit: T,
    k: usize,
    fringe: usize,
) -> Option<Vec<bool>> {
    if k > h || k > w {
        return None;
    }
    let edge = fringe.min(w.max(h));
    let reach = k - 1 + edge;
    let mut runs = vec![0usize; w];
    let mut last = vec![0usize; w];
    let mut result = None;
    let mut next = 0;
    for (y, row) in pixels.chunks_exact(w * c).enumerate() {
        let mut span = 0;
        for (x, p) in row.chunks_exact(c).enumerate() {
            let dark = (p[0] <= limit) & (p[1] <= limit) & (p[2] <= limit);
            runs[x] = if dark { runs[x] + 1 } else { 0 };
            span = if runs[x] >= k { span + 1 } else { 0 };
            if span >= k {
                last[x] = y + 1;
                if result.is_none() {
                    result = Some(vec![false; w * h]);
                }
            }
        }
        // When y reaches a target row + reach, no later square
        // can affect that row. Flush the bottom fringe at the end.
        let end = if y + 1 == h {
            h
        } else {
            (y + 1).saturating_sub(reach)
        };
        if let Some(out) = result.as_mut() {
            for r in next..end {
                let lower = r.saturating_sub(edge);
                let line = &mut out[r * w..(r + 1) * w];
                let mut start = w;
                let mut stop = 0;
                for (j, &stamp) in last.iter().enumerate() {
                    if stamp <= lower {
                        continue;
                    }
                    let left = j.saturating_sub(reach);
                    if left > stop && start < stop {
                        line[start..stop].fill(true);
                        start = w;
                    }
                    start = start.min(left);
                    stop = w.min(j + edge + 1);
                }
                if start < stop {
                    line[start..stop].fill(true);
                }
            }
        }
        next = end;
    }
    result
}

/// Check the first pixel against the ocean colour before scanning the
/// tile. Neither a variable tile nor a uniform ocean is a blank.
pub(super) fn uniform(
    pixels: &[u8],
    channels: usize,
    spread: u8,
    ocean: [u8; 3],
    tolerance: u8,
) -> bool {
    if channels >= 3 && (0..3).all(|i| pixels[i].abs_diff(ocean[i]) <= tolerance) {
        return false;
    }
    let mut lo = pixels[..channels].to_vec();
    let mut hi = lo.clone();
    for pixel in pixels.chunks_exact(channels).skip(1) {
        for (i, &value) in pixel.iter().enumerate() {
            lo[i] = lo[i].min(value);
            hi[i] = hi[i].max(value);
            if hi[i] - lo[i] > spread {
                return false;
            }
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exhaust_small_images() {
        let (w, h) = (4, 3);
        for bits in 0..1u32 << (w * h) {
            let pixels: Vec<u8> = (0..w * h)
                .flat_map(|i| [((bits >> i) & 1) as u8; 3])
                .collect();
            for k in 1..=3 {
                for edge in [0, 1, 6] {
                    let mut expected = vec![false; w * h];
                    for y in 0..=h - k {
                        for x in 0..=w - k {
                            if (y..y + k).all(|r| (x..x + k).all(|j| pixels[3 * (r * w + j)] == 0))
                            {
                                for r in y.saturating_sub(edge)..h.min(y + k + edge) {
                                    for j in x.saturating_sub(edge)..w.min(x + k + edge) {
                                        expected[r * w + j] = true;
                                    }
                                }
                            }
                        }
                    }
                    let actual = mask(&pixels, w, h, 3, 0, k, edge);
                    assert_eq!(actual, expected.contains(&true).then_some(expected));
                }
            }
        }
    }
    #[test]
    fn all_channels_and_ocean() {
        assert!(!uniform(&[24, 44, 77], 3, 2, [24, 44, 78], 3));
        assert!(uniform(&[1, 2, 3, 4, 1, 2, 3, 6], 4, 2, [24, 44, 78], 3));
        assert!(!uniform(&[1, 2, 3, 4, 1, 2, 3, 7], 4, 2, [24, 44, 78], 3));
    }
}
