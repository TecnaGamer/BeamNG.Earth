//! Visibility of terrain blocks from a set of ground-relative viewpoints.
//! The rings are immutable while tracing. Both layouts share the same ray march.
use super::Ring;

#[derive(Debug, PartialEq, Eq)]
pub enum ViewError {
    EyeClass,
    Nan,
    Infinite,
}

/// Indices into the miss batch, in input order. Duplicate keys stay distinct.
/// Don't consult the eye class for a point beyond the last ring.
pub fn viewpoints(
    rings: &[Ring<'_>],
    keys: &[(f64, f64)],
    step: f64,
    eyes: &[f64],
    class: isize,
) -> Result<(Vec<usize>, Vec<[f64; 3]>), ViewError> {
    let mut at = Vec::new();
    let mut views = Vec::new();
    for (index, &(ix, iy)) in keys.iter().enumerate() {
        let (x, y) = (ix * step, iy * step);
        for ring in rings {
            let cell = |d: f64| {
                let v = d / ring.cell;
                if v.is_nan() {
                    Err(ViewError::Nan)
                } else if v.is_infinite() {
                    Err(ViewError::Infinite)
                } else {
                    Ok(v.floor())
                }
            };
            let (i, j) = (cell(x - ring.x0)?, cell(y - ring.y0)?);
            if i >= 0. && j >= 0. && i < ring.n as f64 && j < ring.n as f64 {
                let ground = ring.hi[j as usize * ring.n + i as usize];
                let k = if class < 0 {
                    eyes.len()
                        .checked_add_signed(class)
                        .ok_or(ViewError::EyeClass)?
                } else {
                    class as usize
                };
                let eye = eyes.get(k).ok_or(ViewError::EyeClass)?;
                at.push(index);
                views.push([x, y, f64::from(ground) + eye]);
                break;
            }
        }
    }
    Ok((at, views))
}

pub struct Bitmap {
    blocks: usize,
    pub height: usize,
    pub width: usize,
    pub data: Vec<u8>,
}

#[derive(Clone, Copy)]
pub struct Rules {
    pub azimuths: usize,
    pub gran: usize,
    pub d0: f64,
    pub rmax: f64,
    pub r_occ: f64,
    pub r_tgt: f64,
}

/// Each ring yields one row-major bitmap per view. Packed rows use the
/// high bit first and pad only the end of the whole square.
pub fn trace<const PACKED: bool>(
    rs: &[Ring<'_>],
    views: &[[f64; 3]],
    rules: Rules,
) -> Option<Vec<Bitmap>> {
    let Rules {
        azimuths,
        gran,
        d0,
        rmax,
        r_occ,
        r_tgt,
    } = rules;
    if rs.is_empty() || gran == 0 || azimuths == 0 {
        return None;
    }
    let mut vis = Vec::with_capacity(rs.len());
    for r in rs {
        let len = r.n.checked_mul(r.n)?;
        if r.lo.len() != len || r.hi.len() != len || r.cell <= 0. || r.cell.is_nan() {
            return None;
        }
        let blocks = r.n.div_ceil(gran);
        let (height, width) = if PACKED {
            (1, (blocks * blocks).div_ceil(8))
        } else {
            (blocks, blocks)
        };
        let size = views.len().checked_mul(height * width)?;
        let mut data = Vec::new();
        data.try_reserve_exact(size).ok()?;
        data.resize(size, 0);
        vis.push(Bitmap {
            blocks,
            height,
            width,
            data,
        });
    }
    if views.is_empty() {
        return Some(vis);
    }
    let zmax = rs
        .iter()
        .flat_map(|r| r.hi.iter().copied())
        .fold(f32::MIN, f32::max) as f64;
    let (ko, kt) = (0.5 / r_occ, 0.5 / r_tgt);
    let dirs: Vec<(f64, f64)> = (0..azimuths)
        .map(|k| {
            let a = (k as f64 + 0.5) * std::f64::consts::TAU / azimuths as f64;
            (libm::cos(a), libm::sin(a))
        })
        .collect();
    let last = rs.len() - 1;
    for (vi, &[px, py, eye]) in views.iter().enumerate() {
        // how far each inner ring surely holds a ray from this viewpoint (its edge's nearest distance, less a cell;
        // the next ring goes on from there); the last one: to where the ray leaves it (or rmax)
        let cuts: Vec<f64> = rs
            .iter()
            .map(|r| {
                let w = r.n as f64 * r.cell;
                (px - r.x0)
                    .min(r.x0 + w - px)
                    .min(py - r.y0)
                    .min(r.y0 + w - py)
                    - r.cell
            })
            .collect();
        // the highest a target can reach at d or beyond: a / d - d kt with a = zmax - eye, falling with d for a > 0;
        // for a <= 0 rising to its peak -2 sqrt(-a kt) at d = sqrt(-a / kt), then falling
        let a = zmax - eye;
        let (peak_d, peak) = if a <= 0.0 {
            ((-a / kt).sqrt(), -2.0 * (-a * kt).sqrt())
        } else {
            (0.0, 0.0)
        };
        for &(c, s) in &dirs {
            let mut hor = f64::NEG_INFINITY;
            let mut d = d0;
            'ray: for (k, r) in rs.iter().enumerate() {
                let cut = if k == last {
                    let w = r.n as f64 * r.cell;
                    let exit = |p: f64, lo: f64, u: f64| {
                        if u > 1e-12 {
                            (lo + w - p) / u
                        } else if u < -1e-12 {
                            (lo - p) / u
                        } else {
                            f64::INFINITY
                        }
                    };
                    exit(px, r.x0, c).min(exit(py, r.y0, s)).min(rmax)
                } else {
                    cuts[k]
                };
                let plane = &mut vis[k];
                let gn = plane.blocks;
                let size = plane.height * plane.width;
                let g = &mut plane.data[vi * size..(vi + 1) * size];
                let inv = 1.0 / r.cell;
                let (fx, fy) = ((px - r.x0) * inv, (py - r.y0) * inv);
                let n = r.n;
                while d < cut {
                    let id = 1.0 / d;
                    let bound = if a <= 0.0 && d < peak_d {
                        peak
                    } else {
                        a * id - d * kt
                    };
                    if hor > bound {
                        break 'ray; // nothing farther can rise above the horizon
                    }
                    let i = (fx + c * d * inv).floor();
                    let j = (fy + s * d * inv).floor();
                    if i >= 0.0 && j >= 0.0 && (i as usize) < n && (j as usize) < n {
                        let (i, j) = (i as usize, j as usize);
                        let offset = j * n + i;
                        let (lo, hi) = (r.lo[offset], r.hi[offset]);
                        if (hi as f64 - eye) * id - d * kt > hor {
                            // The production 4x4 blocks need no variable integer divisions per visible sample.
                            let block = if gran == 4 {
                                (j / 4) * gn + i / 4
                            } else {
                                (j / gran) * gn + i / gran
                            };
                            if PACKED {
                                g[block / 8] |= 128 >> (block % 8);
                            } else {
                                g[block] = 1;
                            }
                        }
                        let o = (lo as f64 - eye) * id - d * ko;
                        if o > hor {
                            hor = o;
                        }
                    }
                    d += r.cell;
                }
            }
        }
    }
    Some(vis)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn ring(plane: &[f32]) -> Ring<'_> {
        Ring {
            n: 3,
            lo: plane,
            hi: plane,
            x0: -1.,
            y0: -1.,
            cell: 1.,
        }
    }
    fn rules() -> Rules {
        Rules {
            gran: 1,
            azimuths: 64,
            d0: 0.1,
            rmax: 20.,
            r_occ: 6371000.,
            r_tgt: 7300000.,
        }
    }
    #[test]
    fn first_ring_and_missing_points() {
        let a = [1.; 9];
        let b = [2.; 9];
        let mut outer = ring(&b);
        outer.cell = 2.;
        let (at, views) = viewpoints(
            &[ring(&a), outer],
            &[(0., 0.), (2., 1.), (5., 1.), (0., 0.)],
            1.,
            &[4., 9.],
            -1,
        )
        .unwrap();
        assert_eq!(at, [0, 1, 3]);
        assert_eq!(views, [[0., 0., 10.], [2., 1., 11.], [0., 0., 10.]]);
    }
    #[test]
    fn class_checked_only_on_hit() {
        let a = [0.; 9];
        let rs = [ring(&a)];
        assert_eq!(
            viewpoints(&rs, &[(3., 0.)], 1., &[], 1),
            Ok((vec![], vec![]))
        );
        assert_eq!(
            viewpoints(&rs, &[(0., 0.)], 1., &[], 1),
            Err(ViewError::EyeClass)
        );
        assert_eq!(
            viewpoints(&rs, &[(f64::INFINITY, 0.)], 1., &[], 1),
            Err(ViewError::Infinite)
        );
        assert_eq!(
            viewpoints(&rs, &[(0., f64::NAN)], 1., &[], 1),
            Err(ViewError::Nan)
        );
    }
    #[test]
    fn high_bit_first_and_padding() {
        let a = [0.; 9];
        let rs = [ring(&a)];
        let views = [[0., 0., 10.], [1., 1., 20.]];
        let packed = trace::<true>(&rs, &views, rules()).unwrap().remove(0);
        let full = trace::<false>(&rs, &views, rules()).unwrap().remove(0);
        assert_eq!((packed.height, packed.width), (1, 2));
        assert_eq!((full.height, full.width), (3, 3));
        assert!(full.data.contains(&1));
        for (bits, bytes) in packed.data.chunks_exact(2).zip(full.data.chunks_exact(9)) {
            assert_eq!(bits[1] & 127, 0);
            for (i, &visible) in bytes.iter().enumerate() {
                assert_eq!((bits[i / 8] >> (7 - i % 8)) & 1, visible)
            }
        }
    }
    #[test]
    fn shapes_and_empty_views() {
        let a = [1.; 9];
        let rs = [ring(&a)];
        let input = trace::<false>(&rs, &[], rules()).unwrap().remove(0);
        assert!(input.data.is_empty());
        assert_eq!(input.width, 3);
        assert!(trace::<true>(&[ring(&a[..8])], &[], rules()).is_none());
        assert!(trace::<true>(&rs, &[], Rules { gran: 0, ..rules() }).is_none());
    }
}
