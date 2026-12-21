//! One pass per distinct source. A texture can occupy several slots, such
//! as the normal map providing both blue and alpha in a packed material.
pub fn mask(color: bool, sources: &[String; 4], path: &str) -> u8 {
    if color {
        let rgb = if sources[0] == path { 7 } else { 0 };
        return rgb | if sources[3] == path { 8 } else { 0 };
    }
    sources
        .iter()
        .enumerate()
        .fold(0, |m, (i, p)| if p == path { m | (1 << i) } else { m })
}

// Initialize all four bytes during the first pass, avoiding a separate
// full-buffer zero fill. Subsequent passes only touch their own channels.
pub fn initial(
    color: bool,
    channels: usize,
    rgb: &[u8],
) -> Result<Vec<u8>, std::collections::TryReserveError> {
    let mut pixels = Vec::<[u8; 4]>::new();
    pixels.try_reserve_exact(rgb.len() / channels)?;
    // Every slot gets its final value from exactly one path, so values
    // in slots overwritten by later passes are immaterial.
    if channels == 1 {
        pixels.extend(rgb.iter().map(|&value| [value; 4]));
    } else if color {
        pixels.extend(rgb.chunks_exact(3).map(|s| [s[0], s[1], s[2], s[0]]));
    } else {
        pixels.extend(rgb.chunks_exact(3).map(|s| [s[0], s[0], s[0], s[1]]));
    }
    Ok(pixels.into_flattened())
}

pub fn copy(color: bool, mask: u8, channels: usize, rgba: &mut [u8], rgb: &[u8]) {
    debug_assert_eq!(rgba.len() / 4, rgb.len() / channels);
    if channels == 1 {
        let iter = rgba.chunks_exact_mut(4).zip(rgb);
        match mask {
            1 => {
                for (dst, &v) in iter {
                    dst[0] = v
                }
            }
            2 => {
                for (dst, &v) in iter {
                    dst[1] = v
                }
            }
            8 => {
                for (dst, &v) in iter {
                    dst[3] = v
                }
            }
            _ => {
                for (dst, &v) in iter {
                    for (i, slot) in dst.iter_mut().enumerate() {
                        if mask & (1 << i) != 0 {
                            *slot = v
                        }
                    }
                }
            }
        }
        return;
    }
    let iter = rgba.chunks_exact_mut(4).zip(rgb.chunks_exact(3));
    // Specialize the normal path and the common one-plane updates so
    // there is no per-pixel dispatch on slot names or repeated sources.
    match (color, mask) {
        (_, 1) => {
            for (dst, src) in iter {
                dst[0] = src[0]
            }
        }
        (_, 2) => {
            for (dst, src) in iter {
                dst[1] = src[0]
            }
        }
        (true, 7) => {
            for (dst, src) in iter {
                dst[..3].copy_from_slice(src)
            }
        }
        (true, 8) => {
            for (dst, src) in iter {
                dst[3] = src[0]
            }
        }
        (false, 12) => {
            for (dst, src) in iter {
                dst[2..].copy_from_slice(&src[..2])
            }
        }
        _ => {
            for (dst, src) in iter {
                let values = if color {
                    [src[0], src[1], src[2], src[0]]
                } else {
                    [src[0], src[0], src[0], src[1]]
                };
                for i in 0..4 {
                    if mask & (1 << i) != 0 {
                        dst[i] = values[i]
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_alias_pattern_matches_channel_selection() {
        let rgb = [[10, 11, 12], [20, 21, 22], [30, 31, 32], [40, 41, 42]];
        for pattern in 0usize..256 {
            let ix: [usize; 4] = std::array::from_fn(|i| (pattern >> (i * 2)) & 3);
            let paths = ix.map(|i| i.to_string());
            for color in [false, true] {
                let mut actual = initial(color, 3, &rgb[0]).unwrap();
                for (i, bytes) in rgb.iter().enumerate().skip(1) {
                    copy(
                        color,
                        mask(color, &paths, &i.to_string()),
                        3,
                        &mut actual,
                        bytes,
                    );
                }
                let [a, b, c, d] = ix.map(|i| rgb[i]);
                let expected = if color {
                    [a[0], a[1], a[2], d[0]]
                } else {
                    [a[0], b[0], c[0], d[1]]
                };
                assert_eq!(actual, expected);
            }
        }
    }
}
