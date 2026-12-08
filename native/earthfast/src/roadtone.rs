//! surface.photo_roads' paint in the photo's own tone (the user, 2026-11-11: "look into other ways to get the ground
//! collor, and material to be right" -> "start with 1"): a road kind's colour at a pixel is the photo's own pavement
//! around it (its pixels under that kind, markings, shadow, greenery and cars left out, averaged over a box of
//! `radius` pixels), pulled into the kind's tone range and mixed with its flat colour, instead of one flat colour per
//! kind. Each road keeps its real shade (old asphalt, patches, concrete), and the same photo pixels give the same tone
//! on both sides of a tile edge.

use numpy::{IntoPyArray, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::prelude::*;

/// A sample further than this (8-bit luma) from the first pass's tone at its cell is left out of the second.
const ROBUST_LUMA: f32 = 22.0;
/// A tone row's long form (231): the five of before, then the kind's own sample luma cap (0: sample_luma's), and a
/// light-pavement band (light from, its luma cap, its saturation cap; 0 0 0: none): a tone at least `light from` and
/// no more saturated than the band's saturation cap keeps its luma up to the band's luma cap instead of the kind's
/// (concrete: a concrete motorway's pale grey was pulled down to the paved cap, the user 2026-11-12), faded in over
/// LIGHT_RAMP luma below `light from` and out over half the saturation cap above it (no step along a road whose tone
/// crosses either).
const TONE_COLS: usize = 9;
const LIGHT_RAMP: f32 = 20.0;
/// A tone row's 10th column (699, tq340): the kind's green-cast margin (0: none). Paved and concrete roads in a
/// green-cast aerial (NAIP's G over R by 4-5 even on gravel) kept that cast through the saturation cap (pulled toward the tone's
/// own hue): roads read olive, e.g. (110, 112, 101) sRGB, and the wet look's subtraction multiplied the cast up.
pub(crate) const TONE_COLS_CAST: usize = 10;
/// A warm tone's allowance in green_cast: each unit R is over G allows WARM_ALLOW units of G over min(R, B) (a beige or
/// brown asphalt, R > G > B, keeps its hue; an olive or yellow-green one, G >= R, does not).
const WARM_ALLOW: f32 = 2.0;

/// The tone t (8-bit sRGB units, luma `want`) pulled toward its grey `want` until its green-yellow excess
/// x = (G - min(R, B)) - WARM_ALLOW * max(R - G, 0) is at most margin (margin <= 0: unchanged). A neutral grey (x = 0),
/// a warm or reddish tone (R over G), a bluish or magenta one (G the least) are unchanged; an olive, yellow-green or
/// green-grey one keeps margin of its excess. x scales with the pull (every term a channel difference), so the result's
/// excess is margin exactly and the cap is continuous in t (no step along a road whose tone crosses it). The pull keeps
/// the luma (the weights sum to 1). Fixed f32 formula, the same on every CPU (no FMA contraction, no libm).
#[inline]
pub(crate) fn green_cast(t: &mut [f32; 3], want: f32, margin: f32) {
    if !(margin > 0.0) {
        return;
    }
    let x = (t[1] - t[0].min(t[2])) - WARM_ALLOW * (t[0] - t[1]).max(0.0);
    if x > margin {
        let f = margin / x;
        for v in t.iter_mut() { *v = want + (*v - want) * f; }
    }
}

/// A tone row's green-cast margin (column 9; 0 for the shorter rows).
#[inline]
pub(crate) fn cast_margin(tn: &numpy::ndarray::ArrayView2<f32>, q: usize) -> f32 {
    if tn.ncols() >= TONE_COLS_CAST { tn[[q, 9]] } else { 0.0 }
}

/// Box sums (radius r, clipped at the edges) of the planes v (n planes of h x w), by summed-area tables.
pub(crate) fn box_sum(v: &[f32], h: usize, w: usize, r: usize) -> Vec<f32> {
    let mut sat = vec![0f64; (h + 1) * (w + 1)];
    for j in 0..h {
        let mut row = 0f64;
        for i in 0..w {
            row += v[j * w + i] as f64;
            sat[(j + 1) * (w + 1) + i + 1] = sat[j * (w + 1) + i + 1] + row;
        }
    }
    let mut out = vec![0f32; h * w];
    for j in 0..h {
        let j0 = j.saturating_sub(r);
        let j1 = (j + r + 1).min(h);
        for i in 0..w {
            let i0 = i.saturating_sub(r);
            let i1 = (i + r + 1).min(w);
            let s = sat[j1 * (w + 1) + i1] - sat[j0 * (w + 1) + i1] - sat[j1 * (w + 1) + i0] + sat[j0 * (w + 1) + i0];
            out[j * w + i] = s as f32;
        }
    }
    out
}

/// The photo rgb (h, w, 3) with thick lines painted in as earthfast.paint_lines (segs (m, 4) pixel ends, hw (m,) half
/// widths, kind (m,) into colors (k, 4: r g b, opacity), the last kind wins where they overlap), each kind's colour
/// taken from the photo: tone (k, 5) per kind: (luma min, luma max, saturation max, share of the photo's tone (0: the
/// flat colour), the least samples in the box for any photo tone). A pixel is a sample of a kind when the kind covers
/// it whole and no later kind does, its luma is in [sample_luma.0, sample_luma.1] (markings and shadow out), it is not
/// green (g over both r and b by green_margin) and its saturation is under sample_sat (cars). The samples' mean over
/// the box of radius pixels is pulled to the kind's luma range and saturation cap (and a 10-column row's green cast to
/// its margin: green_cast), then mixed with the flat colour.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn paint_lines_toned<'py>(py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, segs: PyReadonlyArray2<'py, f64>,
                              hw: PyReadonlyArray1<'py, f64>, kind: PyReadonlyArray1<'py, u8>,
                              colors: PyReadonlyArray2<'py, f32>, tone: PyReadonlyArray2<'py, f32>, radius: usize,
                              sample_luma: (f32, f32), sample_sat: f32, green_margin: f32)
                              -> PyResult<Bound<'py, numpy::PyArray3<u8>>> {
    let img = rgb.as_array();
    let sg = segs.as_array();
    let hw = hw.as_array();
    let kd = kind.as_array();
    let col = colors.as_array();
    let tn = tone.as_array();
    let m = sg.nrows();
    if sg.ncols() != 4 || hw.len() != m || kd.len() != m || col.ncols() != 4 || img.shape()[2] != 3
        || tn.nrows() != col.nrows() || (tn.ncols() != 5 && tn.ncols() != TONE_COLS && tn.ncols() != TONE_COLS_CAST) {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "paint_lines_toned: rgb (h, w, 3), segs (m, 4), hw (m,), kind (m,), colors (k, 4), tone (k, 5, 9 or 10)"));
    }
    let k = col.nrows();
    if kd.iter().any(|&v| v as usize >= k) {
        return Err(pyo3::exceptions::PyValueError::new_err("paint_lines_toned: a kind past the colours"));
    }
    let out = py.detach(|| {
        let (h, w) = (img.shape()[0], img.shape()[1]);
        let cov = line_cover(h, w, k, m, |s| (sg[[s, 0]], sg[[s, 1]], sg[[s, 2]], sg[[s, 3]], hw[s], kd[s]));
        tone_paint(img, &cov, k, col, tn, radius, sample_luma, sample_sat, green_margin)
    });
    Ok(out.into_pyarray(py))
}

/// Each kind's coverage (k planes of h x w) of m thick lines, seg(s) -> (ax, ay, bx, by, half width, kind) in pixels:
/// the largest over the kind's segments of clamp(hw - distance + 0.5, 0, 1) (round ends and joints, a one-pixel
/// antialiased edge). paint_lines_toned's loop, shared with paintlist.rs (one loop, the same bits).
pub(crate) fn line_cover(h: usize, w: usize, k: usize, m: usize, seg: impl Fn(usize) -> (f64, f64, f64, f64, f64, u8))
                         -> Vec<f32> {
    let mut cov = vec![0f32; k * h * w];
    for s in 0..m {
        let (ax, ay, bx, by, r, kq) = seg(s);
        if !(r > 0.0) || !ax.is_finite() || !ay.is_finite() || !bx.is_finite() || !by.is_finite() {
            continue;
        }
        let pad = r + 1.0;
        let c0 = (ax.min(bx) - pad).floor().max(0.0);
        let c1 = (ax.max(bx) + pad).ceil().min(w as f64);
        let r0 = (ay.min(by) - pad).floor().max(0.0);
        let r1 = (ay.max(by) + pad).ceil().min(h as f64);
        if c0 >= c1 || r0 >= r1 {
            continue;
        }
        let (dx, dy) = (bx - ax, by - ay);
        let l2 = dx * dx + dy * dy;
        let base = kq as usize * h * w;
        for j in r0 as usize..r1 as usize {
            let py_ = j as f64 + 0.5;
            for i in c0 as usize..c1 as usize {
                let px_ = i as f64 + 0.5;
                let t = if l2 > 0.0 { (((px_ - ax) * dx + (py_ - ay) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
                let (ex, ey) = (px_ - ax - t * dx, py_ - ay - t * dy);
                let c = (r - (ex * ex + ey * ey).sqrt() + 0.5).clamp(0.0, 1.0) as f32;
                let v = &mut cov[base + j * w + i];
                if c > *v { *v = c; }
            }
        }
    }
    cov
}

/// paint_lines_toned's toning for one surface given as a coverage mask: the photo rgb (h, w, 3) with cover (h, w;
/// 0..1) painted in color (4: r g b, opacity) in the photo's own tone (tone (5): as paint_lines_toned's per kind).
/// surface.photo_pads: parking lots, gas station pads (the user, 2026-11-11: "utiluze and revfine this method of
/// texturing the ground more").
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn paint_cover_toned<'py>(py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, cover: PyReadonlyArray2<'py, f32>,
                              color: PyReadonlyArray1<'py, f32>, tone: PyReadonlyArray1<'py, f32>, radius: usize,
                              sample_luma: (f32, f32), sample_sat: f32, green_margin: f32)
                              -> PyResult<Bound<'py, numpy::PyArray3<u8>>> {
    let img = rgb.as_array();
    let cv = cover.as_array();
    let c = color.as_array();
    let t = tone.as_array();
    if img.shape()[2] != 3 || cv.shape() != &img.shape()[..2] || c.len() != 4
        || (t.len() != 5 && t.len() != TONE_COLS && t.len() != TONE_COLS_CAST) {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "paint_cover_toned: rgb (h, w, 3), cover (h, w), color (4,), tone (5, 9 or 10,)"));
    }
    let col = numpy::ndarray::Array2::from_shape_vec((1, 4), c.to_vec()).unwrap();
    let tn = numpy::ndarray::Array2::from_shape_vec((1, t.len()), t.to_vec()).unwrap();
    let cov: Vec<f32> = cv.iter().map(|v| v.clamp(0.0, 1.0)).collect();
    let out = py.detach(|| tone_paint(img, &cov, 1, col.view(), tn.view(), radius, sample_luma, sample_sat, green_margin));
    Ok(out.into_pyarray(py))
}

/// The toning and painting shared by paint_lines_toned and paint_cover_toned: cov holds k coverage planes (h x w).
#[allow(clippy::too_many_arguments)]
pub(crate) fn tone_paint(img: numpy::ndarray::ArrayView3<u8>, cov: &[f32], k: usize, col: numpy::ndarray::ArrayView2<f32>,
              tn: numpy::ndarray::ArrayView2<f32>, radius: usize, sample_luma: (f32, f32), sample_sat: f32,
              green_margin: f32) -> numpy::ndarray::Array3<u8> {
    let (h, w) = (img.shape()[0], img.shape()[1]);
    // each kind's samples (whole under it, no later kind over it), summed on a grid of f x f pixel cells (the
    // tone varies over metres: a 4-16x smaller box filter), their box means interpolated back per pixel
    let f = (radius / 3).max(1);
    let (gh, gw) = ((h + f - 1) / f, (w + f - 1) / f);
    let rc = ((radius + f / 2) / f).max(1);
    // (one pass: a pixel is a sample of the last kind over it, when that kind covers it whole; the second pass
    // keeps only the samples within ROBUST_LUMA of the first pass's tone at their cell: parked cars, debris and
    // old markings left dark or pale smudges in a plain mean)
    let gather = |first: Option<&Vec<Option<[Vec<f32>; 4]>>>| -> Vec<Option<[Vec<f32>; 4]>> {
        let mut planes: Vec<[Vec<f32>; 4]> = (0..k).map(|q| if tn[[q, 3]] > 0.0 {
            [vec![0f32; gh * gw], vec![0f32; gh * gw], vec![0f32; gh * gw], vec![0f32; gh * gw]]
        } else {
            [Vec::new(), Vec::new(), Vec::new(), Vec::new()]
        }).collect();
        let mut seen = vec![false; k];
        for p in 0..h * w {
            let mut top = usize::MAX;
            for q in (0..k).rev() {
                if cov[q * h * w + p] > 0.0 {
                    top = q;
                    break;
                }
            }
            if top == usize::MAX || cov[top * h * w + p] < 1.0 || planes[top][0].is_empty() {
                continue;
            }
            let (j, i) = (p / w, p % w);
            let (r, g, b) = (img[[j, i, 0]] as f32, img[[j, i, 1]] as f32, img[[j, i, 2]] as f32);
            let luma = 0.299 * r + 0.587 * g + 0.114 * b;
            let mx = r.max(g).max(b);
            let sat = if mx > 0.0 { (mx - r.min(g).min(b)) / mx } else { 0.0 };
            let cap = if tn.ncols() >= TONE_COLS && tn[[top, 5]] > 0.0 { tn[[top, 5]] } else { sample_luma.1 };
            if luma < sample_luma.0 || luma > cap || sat > sample_sat
                || (g > r + green_margin && g > b + green_margin) {
                continue;
            }
            let c = (j / f) * gw + i / f;
            if let Some(first) = first {
                if let Some(t) = &first[top] {
                    if t[0][c].is_finite() {
                        let l0 = 0.299 * t[0][c] + 0.587 * t[1][c] + 0.114 * t[2][c];
                        if (luma - l0).abs() > ROBUST_LUMA {
                            continue;
                        }
                    }
                }
            }
            let pl = &mut planes[top];
            pl[0][c] += 1.0;
            pl[1][c] += r;
            pl[2][c] += g;
            pl[3][c] += b;
            seen[top] = true;
        }
        let mut tones: Vec<Option<[Vec<f32>; 4]>> = Vec::with_capacity(k);
        for (q, planes) in planes.into_iter().enumerate() {
            if !seen[q] {
                tones.push(None);
                continue;
            }
            let [n, sr, sg_, sb] = planes;
            let n = box_sum(&n, gh, gw, rc);
            // (each cell's box mean, nan where too few samples: the flat colour there)
            let least = tn[[q, 4]].max(1.0);
            let (sr, sg_, sb) = (box_sum(&sr, gh, gw, rc), box_sum(&sg_, gh, gw, rc), box_sum(&sb, gh, gw, rc));
            let mut mr = vec![f32::NAN; gh * gw];
            let mut mg = vec![f32::NAN; gh * gw];
            let mut mb = vec![f32::NAN; gh * gw];
            for c in 0..gh * gw {
                if n[c] >= least {
                    mr[c] = sr[c] / n[c];
                    mg[c] = sg_[c] / n[c];
                    mb[c] = sb[c] / n[c];
                }
            }
            tones.push(Some([mr, mg, mb, n]));
        }
        tones
    };
    let first = gather(None);
    let tones = gather(Some(&first));
    // a pixel's tone: the cells' means round it, bilinear over the ones that have one
    let tone_at = |t: &[Vec<f32>; 4], j: usize, i: usize| -> Option<([f32; 3], f32)> {
        let gy = ((j as f32 + 0.5) / f as f32 - 0.5).clamp(0.0, (gh - 1) as f32);
        let gx = ((i as f32 + 0.5) / f as f32 - 0.5).clamp(0.0, (gw - 1) as f32);
        let (y0, x0) = (gy.floor() as usize, gx.floor() as usize);
        let (y1, x1) = ((y0 + 1).min(gh - 1), (x0 + 1).min(gw - 1));
        let (fy, fx) = (gy - y0 as f32, gx - x0 as f32);
        let mut acc = [0f32; 3];
        let mut wsum = 0f32;
        for &(yy, xx, wt) in &[(y0, x0, (1.0 - fy) * (1.0 - fx)), (y0, x1, (1.0 - fy) * fx), (y1, x0, fy * (1.0 - fx)),
                               (y1, x1, fy * fx)] {
            let c = yy * gw + xx;
            if wt > 0.0 && t[0][c].is_finite() {
                acc[0] += t[0][c] * wt;
                acc[1] += t[1][c] * wt;
                acc[2] += t[2][c] * wt;
                wsum += wt;
            }
        }
        // (and the share of the weight that had a tone: the flat colour fades in where the samples end, no step)
        if wsum > 1e-6 { Some(([acc[0] / wsum, acc[1] / wsum, acc[2] / wsum], wsum)) } else { None }
    };
    let mut out = img.to_owned();
    for q in 0..k {
        let base = q * h * w;
        let flat = [col[[q, 0]], col[[q, 1]], col[[q, 2]]];
        let alpha = col[[q, 3]];
        let (lmin, lmax, smax, share) = (tn[[q, 0]], tn[[q, 1]], tn[[q, 2]], tn[[q, 3]]);
        for p in 0..h * w {
            let a = cov[base + p] * alpha;
            if a <= 0.0 { continue; }
            let mut c = flat;
            if let Some(tq) = &tones[q] {
                if let Some((mut t, cover)) = tone_at(tq, p / w, p % w) {
                    // (pulled to the kind's range: luma first, then the saturation toward its grey)
                    let luma = 0.299 * t[0] + 0.587 * t[1] + 0.114 * t[2];
                    let (mut lmax, mut smax) = (lmax, smax);
                    if tn.ncols() >= TONE_COLS && tn[[q, 7]] > lmax {
                        // (light pavement: the band's caps, faded in over LIGHT_RAMP luma below its start and out
                        // over half its saturation cap above that cap)
                        let mx0 = t[0].max(t[1]).max(t[2]);
                        let sat0 = if mx0 > 0.0 { (mx0 - t[0].min(t[1]).min(t[2])) / mx0 } else { 0.0 };
                        let (from, lcap, scap) = (tn[[q, 6]], tn[[q, 7]], tn[[q, 8]]);
                        let wl = ((luma - (from - LIGHT_RAMP)) / LIGHT_RAMP).clamp(0.0, 1.0);
                        let ws = if scap > 0.0 { ((1.5 * scap - sat0) / (0.5 * scap)).clamp(0.0, 1.0) } else { 1.0 };
                        let wgt = wl * ws;
                        lmax += (lcap - lmax) * wgt;
                        if scap > 0.0 && scap < smax { smax += (scap - smax) * wgt; }
                    }
                    let want = luma.clamp(lmin, lmax);
                    if luma > 0.0 {
                        for v in t.iter_mut() { *v *= want / luma; }
                    }
                    let mx = t[0].max(t[1]).max(t[2]);
                    let sat = if mx > 0.0 { (mx - t[0].min(t[1]).min(t[2])) / mx } else { 0.0 };
                    if sat > smax && sat > 0.0 {
                        let f = smax / sat;
                        for v in t.iter_mut() { *v = want + (*v - want) * f; }
                    }
                    // (and a green cast held to the kind's margin: paved, concrete)
                    green_cast(&mut t, want, cast_margin(&tn, q));
                    for ch in 0..3 { c[ch] = flat[ch] + (t[ch] - flat[ch]) * share * cover; }
                }
            }
            let (j, i) = (p / w, p % w);
            for ch in 0..3 {
                let v = out[[j, i, ch]] as f32 * (1.0 - a) + c[ch] * a;
                out[[j, i, ch]] = (v + 0.5).clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::{Array2, Array3};

    fn luma(t: &[f32; 3]) -> f32 { 0.299 * t[0] + 0.587 * t[1] + 0.114 * t[2] }
    fn excess(t: &[f32; 3]) -> f32 { (t[1] - t[0].min(t[2])) - WARM_ALLOW * (t[0] - t[1]).max(0.0) }
    fn capped(t: [f32; 3], m: f32) -> [f32; 3] {
        let mut v = t;
        green_cast(&mut v, luma(&t), m);
        v
    }

    #[test]
    fn olive_and_yellow_green_go_neutral() {
        // (an olive road tone; a yellow-green; NAIP's cast on pale concrete)
        for t in [[110.0, 112.0, 101.0], [120.0, 130.0, 90.0], [168.0, 178.0, 160.0], [95.0, 105.0, 105.0]] {
            let v = capped(t, 4.0);
            assert!((excess(&v) - 4.0).abs() < 1e-3, "{t:?} -> {v:?}");
            assert!((luma(&v) - luma(&t)).abs() < 1e-3, "luma kept: {t:?} -> {v:?}");
            assert!(v[1] - v[0].min(v[2]) <= 4.0 + 1e-3, "{t:?} -> {v:?}");
        }
        let v = capped([110.0, 112.0, 101.0], 4.0);
        assert!(v[1] - v[2] < 5.0 && (v[1] - v[0]).abs() < 1.0, "olive -> neutral-ish: {v:?}");
    }

    #[test]
    fn grey_warm_and_blue_unchanged() {
        for t in [[100.0, 100.0, 100.0], [95.0, 95.0, 94.0], [172.0, 170.0, 164.0], [100.0, 101.0, 98.0],
                  [120.0, 115.0, 105.0], [112.0, 92.0, 68.0], [182.0, 168.0, 160.0], [100.0, 100.0, 110.0],
                  [120.0, 90.0, 120.0]] {
            assert_eq!(capped(t, 4.0), t, "{t:?}");
        }
        // margin 0: off (dirt, gravel, cobble rows), whatever the tone
        for t in [[110.0, 112.0, 101.0], [60.0, 90.0, 40.0]] {
            assert_eq!(capped(t, 0.0), t);
        }
    }

    #[test]
    fn boundary_and_continuity() {
        // x exactly the margin: unchanged; just over: pulled to it (no step)
        let t = [100.0, 104.0, 100.0];
        assert_eq!(capped(t, 4.0), t);
        let u = capped([100.0, 104.01, 100.0], 4.0);
        assert!((u[1] - 104.0).abs() < 0.02, "{u:?}");
        // R = G crossing: the warm allowance fades in continuously
        let a = capped([115.0, 115.0, 100.0], 4.0);
        let b = capped([115.01, 115.0, 100.0], 4.0);
        for ch in 0..3 { assert!((a[ch] - b[ch]).abs() < 0.05, "{a:?} {b:?}"); }
        // idempotent
        let v = capped([110.0, 112.0, 101.0], 4.0);
        assert_eq!(capped(v, 4.0), v);
    }

    /// A uniform, fully covered patch of photo pixel px painted as one kind (production rows: paved margin 4, dirt
    /// margin 0; row9: the same row without the 10th column, 698's path): the centre's painted colour, and the
    /// threaded kernel's (the same bytes).
    fn patch(px: [u8; 3], dirt: bool, row9: bool) -> [u8; 3] {
        let (h, w) = (24, 24);
        let mut img = Array3::<u8>::zeros((h, w, 3));
        for j in 0..h { for i in 0..w { for ch in 0..3 { img[[j, i, ch]] = px[ch]; } } }
        let cov = vec![1f32; h * w];
        let (flat, mut row) = if dirt {
            (vec![112.0, 92.0, 68.0, 0.70], vec![70.0, 150.0, 0.45, 0.6, 12.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        } else {
            (vec![95.0, 95.0, 94.0, 1.0], vec![55.0, 135.0, 0.14, 0.75, 12.0, 215.0, 150.0, 205.0, 0.11, 4.0])
        };
        if row9 { row.pop(); }
        let n = row.len();
        let col = Array2::from_shape_vec((1, 4), flat).unwrap();
        let t = Array2::from_shape_vec((1, n), row).unwrap();
        let out = tone_paint(img.view(), &cov, 1, col.view(), t.view(), 6, (40.0, 185.0), 0.30, 10.0);
        let mut d = img.clone();
        let cover = crate::paintpar::Cover { planes: vec![Some(cov.clone())], rows: (0, 24) };
        crate::paintpar::tone_paint_sparse(&mut d, &cover, &crate::paintpar::Tone {
            colors: col.view(), tone: t.view(), radius: 6, luma: (40.0, 185.0), sat: 0.30, green: 10.0 }, None);
        assert_eq!(out, d, "paintpar == roadtone: {px:?}");
        [out[[12, 12, 0]], out[[12, 12, 1]], out[[12, 12, 2]]]
    }

    #[test]
    fn warm_pavement_and_dirt_stay_samples() {
        // (Codex r340dry P2 #2: an excess-green sample test, 2G - R - B > 2 * 10, emptied the window of warm beige
        // pavement and brown dirt whose red leads: (189, 174, 138) painted flat (95, 95, 94) beside (189, 174, 139)'s
        // (129, 125, 114). The sample test is 698's again, G over both R and B by the margin.)
        let near = |a: [u8; 3], b: [u8; 3], d: i32| (0..3).all(|c| (a[c] as i32 - b[c] as i32).abs() <= d);
        // 698's own path (9-column row: no cast) gives 698's colour for both pixels
        for px in [[189, 174, 139], [189, 174, 138]] {
            assert!(near(patch(px, false, true), [129, 125, 114], 1), "{px:?}: {:?}", patch(px, false, true));
        }
        // paved (margin 4): one unit of blue is no step; warm beige keeps its photo tone, not the flat colour
        let (a, b) = (patch([189, 174, 139], false, false), patch([189, 174, 138], false, false));
        assert!(near(a, b, 1) && near(a, [129, 125, 114], 3), "{a:?} {b:?}");
        for px in [[180, 165, 128], [176, 163, 135]] {
            let (old, new) = (patch(px, false, true), patch(px, false, false));
            assert!(!near(new, [95, 95, 94], 8) && near(old, new, 3) && new[0] > new[2], "{px:?}: {old:?} -> {new:?}");
        }
        // dirt (margin 0): 698's bytes exactly, and a brown photo tone, not the flat colour
        for px in [[150, 140, 107], [189, 174, 138], [180, 165, 128]] {
            let (old, new) = (patch(px, true, true), patch(px, true, false));
            assert_eq!(old, new, "{px:?}");
            assert!(!near(new, [112, 92, 68], 8), "{px:?}: {new:?}");
        }
    }

    /// A road photo with an olive pavement, painted twice (the same bytes), and through the 9-column row (no cap).
    fn olive_photo() -> (Array3<u8>, Vec<f32>) {
        let (h, w) = (24, 24);
        let mut img = Array3::<u8>::zeros((h, w, 3));
        for j in 0..h {
            for i in 0..w {
                let n = ((i * 7 + j * 13) % 5) as u8;      // (a little texture: sums in a fixed order)
                img[[j, i, 0]] = 108 + n;
                img[[j, i, 1]] = 111 + n;
                img[[j, i, 2]] = 99 + n;
            }
        }
        (img, vec![1f32; h * w])
    }

    #[test]
    fn tone_paint_caps_the_cast_and_is_repeatable() {
        let (img, cov) = olive_photo();
        let col = Array2::from_shape_vec((1, 4), vec![95.0, 95.0, 94.0, 1.0]).unwrap();
        let row9 = vec![55.0, 135.0, 0.14, 0.75, 12.0, 215.0, 150.0, 205.0, 0.11];
        let mut row10 = row9.clone();
        row10.push(4.0);
        let t9 = Array2::from_shape_vec((1, 9), row9).unwrap();
        let t10 = Array2::from_shape_vec((1, 10), row10).unwrap();
        let run = |t: &Array2<f32>| tone_paint(img.view(), &cov, 1, col.view(), t.view(), 6, (40.0, 185.0), 0.30, 10.0);
        let (a, b, old) = (run(&t10), run(&t10), run(&t9));
        assert_eq!(a, b, "the same bytes twice");
        let mean = |o: &Array3<u8>, ch: usize| o.slice(numpy::ndarray::s![.., .., ch]).iter().map(|&v| v as u32).sum::<u32>()
            as f32 / (24.0 * 24.0);
        let (or, og, ob) = (mean(&old, 0), mean(&old, 1), mean(&old, 2));
        let (nr, ng, nb) = (mean(&a, 0), mean(&a, 1), mean(&a, 2));
        assert!(og - or.min(ob) > 5.0, "the uncapped row keeps the cast: {or} {og} {ob}");
        assert!(ng - nr.min(nb) <= 4.0, "capped: {nr} {ng} {nb}");
        // the order of the kinds' planes: an uncovered second kind changes nothing
        let col2 = Array2::from_shape_vec((2, 4), vec![95.0, 95.0, 94.0, 1.0, 172.0, 170.0, 164.0, 1.0]).unwrap();
        let mut rows = t10.as_slice().unwrap().to_vec();
        rows.extend_from_slice(&[70.0, 205.0, 0.12, 0.8, 12.0, 215.0, 0.0, 0.0, 0.0, 4.0]);
        let t2 = Array2::from_shape_vec((2, 10), rows).unwrap();
        let mut cov2 = cov.clone();
        cov2.extend(std::iter::repeat(0f32).take(24 * 24));
        let c = tone_paint(img.view(), &cov2, 2, col2.view(), t2.view(), 6, (40.0, 185.0), 0.30, 10.0);
        assert_eq!(a, c);
        // paintpar's threaded kernel: the same bytes
        let mut d = img.clone();
        let cover = crate::paintpar::Cover { planes: vec![Some(cov.clone())], rows: (0, 24) };
        crate::paintpar::tone_paint_sparse(&mut d, &cover, &crate::paintpar::Tone {
            colors: col.view(), tone: t10.view(), radius: 6, luma: (40.0, 185.0), sat: 0.30, green: 10.0 }, None);
        assert_eq!(a, d);
    }
}
