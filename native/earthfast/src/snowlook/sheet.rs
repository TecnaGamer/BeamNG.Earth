//! The ice on the lakes near the car (server/seaice.py is the glue): the water there is the mod's own water objects, drawn
//! over the ground's photo, so a frozen lake's white never shows under them. Each tile of still water that is frozen gets one
//! flat sheet of one colour, the photo's own over still water at the tile's level (snowlook.rs), and its water is not drawn.
//! All or nothing a tile: a tile that is part water, part ice needs both drawn. Pure, one thread, the same bits everywhere.

use super::*;

/// near_ice_points and SnowLook.lake_sheet as seaice.py calls them.
pub const NEAR_ICE_ABI: u32 = 1;

/// Points a side of a tile.
const SIDE: usize = 9;
/// The lake where it is open (sRGB): the photo has its own texel there, a sheet this. (Under the snow: ICE_BED, both.)
const WINTER_WATER: [f64; 3] = [40.0, 52.0, 56.0];
/// The photo past the sheets' end is a far tile's, of about this many metres a texel: its patches are drawn as there.
const SEEN_TEXEL_M: f64 = 7.0;
const NOISE_SAMPLES: usize = 64;
/// A tile's mean ice_white from which it gets a sheet, and how much of the water its snow must hide.
const ICE_LEAST: f64 = 0.9;
const HIDE_LEAST: f64 = 0.2;
/// A tile with more than one in this many of its points in moving water (a river's mouth) stays water.
const MOVING_ONE_IN: usize = 10;

/// The points of water tiles (n, 6) of (x, y, z of the centre, side, the normal's x and y: seatiles.Tile), row by row from the
/// south-west, tile after tile: (xs, ys, zs), zs on the tilted tile.
pub fn tile_points(tiles: ArrayView2<f64>) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let n = tiles.shape()[0] * SIDE * SIDE;
    let (mut xs, mut ys, mut zs) = (Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n));
    for t in tiles.outer_iter() {
        let at = |k: usize| ((k as f64 + 0.5) / SIDE as f64 - 0.5) * t[3];
        for j in 0..SIDE {
            for i in 0..SIDE {
                let (dx, dy) = (at(i), at(j));
                xs.push(t[0] + dx);
                ys.push(t[1] + dy);
                zs.push(t[2] - t[4] * dx - t[5] * dy);
            }
        }
    }
    (xs, ys, zs)
}

/// tile_points for seaice.py: (xs, ys, zs, points a tile).
#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn near_ice_points<'py>(py: Python<'py>, tiles: PyReadonlyArray2<'py, f64>)
                            -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, usize)> {
    let tiles = tiles.as_array();
    if tiles.shape()[1] != 6 {
        return Err(PyValueError::new_err("near_ice_points: tiles of (x, y, z, size, nx, ny)"));
    }
    let (xs, ys, zs) = tile_points(tiles);
    Ok((xs.into_pyarray(py), ys.into_pyarray(py), zs.into_pyarray(py), SIDE * SIDE))
}

impl SnowLook {
    /// (how white the ice is 0..1, how much of the water the snow on it hides 0..1, the colour) of still water at a frame
    /// point, flat at z: apply_core's of a texel WINTER_WATER the map calls still water, SEEN_TEXEL_M wide.
    /// (What hides enough is told by the even share, whatever the patches.)
    fn still_water(&self, x: f64, y: f64, z: f64, patches: &(f64, Vec<f64>)) -> (f64, f64, [f64; 3]) {
        let p = &self.p;
        let q = self.point_on(x, y, z, 0.0, 0.0);
        let ice = ice_white(q.rd[ICE_SLOT], q.rd[ICE_WIDE], q.wlake);
        let a = if q.c > 1e-4 { p.even(q.c, p.even_scale()) } else { 0.0 };
        if a <= 0.0 {
            return (ice, 0.0, WINTER_WATER);    // (frozen, its snow too thin to be drawn)
        }
        // (the open look and the all frozen one, and evenly between them with the ice, as apply_core's)
        let (opacity, open) = (self.opacity(q.d), 1.0 - p.open_dark * q.c.min(1.0));
        let hide = self.seen_share(q.c, patches) * opacity;
        let (colour, sh) = (p.snow_colour(q.g.clamp(0.0, 3.0)), p.snow_shade(0.0, 1.0));
        let bed = smooth(hide, 0.0, ICE_BED_BY);
        (ice, a * opacity * ice, [0usize, 1, 2].map(|ch| {
            let under = WINTER_WATER[ch] + (ICE_BED[ch] - WINTER_WATER[ch]) * bed;
            let (wet, iced) = (WINTER_WATER[ch] * open, under + (colour[ch] * sh - under) * hide);
            wet + (iced - wet) * ice
        }))
    }

    /// The far photo's patches as a sheet of one colour has them: (their weight at SEEN_TEXEL_M a texel, samples of their noise,
    /// the same for every tile: a small one's own would make it lighter or darker than its neighbour).
    fn seen_patches(&self) -> (f64, Vec<f64>) {
        let p = &self.p;
        let fade = |scale: f64| (1.0 - 1.5 * SEEN_TEXEL_M / scale).clamp(0.0, 1.0);
        let (w1, w2) = (p.patch_w * fade(p.patch_m.0), (1.0 - p.patch_w) * fade(p.patch_m.1));
        let wn = (w1 + w2).min(1.0);
        if wn <= 0.0 {
            return (0.0, Vec::new());
        }
        let at = |k: usize| (k as f64 * 0.731, k as f64 * 1.377);
        (wn, (0..NOISE_SAMPLES).map(|k| {
            let (x, y) = at(k);
            (w1 * vnoise(x, y, 11) + w2 * vnoise(x, y, 12)) / wn
        }).collect())
    }

    /// The mean share of the ground a cover hides in such a photo (apply_core's a, over its patches).
    fn seen_share(&self, c: f64, patches: &(f64, Vec<f64>)) -> f64 {
        let (p, (wn, noise)) = (&self.p, patches);
        let even = p.even(c, p.even_scale());
        if noise.is_empty() {
            return even;
        }
        let shares = noise.iter().map(|n| ((c * p.gain - p.bias - n) / p.soft + 0.5).clamp(0.0, 1.0)).sum::<f64>();
        wn * shares / noise.len() as f64 + (1.0 - wn) * even
    }

    /// Each tile's sheet (r, g, b, 255), or zeros (it stays water), from its per_tile points.
    pub fn lake_sheet_core(&self, xs: &[f64], ys: &[f64], zs: &[f64], moving: &[u8], per_tile: usize) -> Array2<u8> {
        let mut out = Array2::<u8>::zeros((xs.len() / per_tile, 4));
        let patches = self.seen_patches();
        for (t, mut row) in out.outer_iter_mut().enumerate() {
            let points = t * per_tile..(t + 1) * per_tile;
            let still = points.clone().filter(|&k| moving[k] == 0).count();
            if still == 0 || (per_tile - still) * MOVING_ONE_IN > per_tile {
                continue;
            }
            let (mut ice, mut hide, mut rgb) = (0.0f64, 0.0f64, [0.0f64; 3]);
            for k in points.filter(|&k| moving[k] == 0) {
                let at = self.still_water(xs[k], ys[k], zs[k], &patches);
                ice += at.0;
                hide += at.1;
                for ch in 0..3 {
                    rgb[ch] += at.2[ch];
                }
            }
            let n = still as f64;
            // (1e-9: a sum of equal shares can end a bit below their number of times one)
            if ice / n < ICE_LEAST - 1e-9 || hide / n < HIDE_LEAST - 1e-9 {
                continue;
            }
            for ch in 0..3 {
                row[ch] = (rgb[ch] / n + 0.5).floor().clamp(0.0, 255.0) as u8;
            }
            row[3] = 255;
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::super::check::{country, PARAMS};
    use super::*;

    const SIZE: f64 = 2000.0;

    /// A wide lake everywhere, its ice in eighths, at 300 m.
    fn lake(ice: i32) -> SnowLook {
        let p = SnowParams::from_slice(&PARAMS).unwrap();
        country(p, SIZE, Array2::from_elem((60, 60), 240), (ice, ice), Array2::from_elem((33, 33), 300.0))
    }

    fn sheet(look: &SnowLook, tiles: &[[f64; 6]], moving: impl Fn(usize) -> bool) -> Vec<[u8; 4]> {
        let t = Array2::from_shape_fn((tiles.len(), 6), |(k, q)| tiles[k][q]);
        let (xs, ys, zs) = tile_points(t.view());
        let m: Vec<u8> = (0..xs.len()).map(|k| moving(k) as u8).collect();
        look.lake_sheet_core(&xs, &ys, &zs, &m, SIDE * SIDE).outer_iter().map(|r| [r[0], r[1], r[2], r[3]]).collect()
    }

    const TILE: [f64; 6] = [100.0, -50.0, 300.0, 512.0, 0.0, 0.0];

    #[test]
    fn a_sheet_is_what_the_photo_paints() {
        let px = 256;
        for ice in [6, 7, 8] {
            let mut look = lake(ice);
            let got = sheet(&look, &[TILE], |_| false)[0];
            look.water = Some(Array2::from_elem((px, px), WATER_STILL));
            let img = Array3::from_shape_fn((px, px, 3), |(_, _, ch)| WINTER_WATER[ch] as u8);
            let photo = look.apply_core(img.view(), None).expect("snow");
            for ch in 0..3 {
                let want = photo[[px / 2, px / 2, ch]] as i32;
                assert!((got[ch] as i32 - want).abs() <= 2, "ice {ice}: {got:?}, the photo's channel {ch} is {want}");
            }
            assert_eq!(got[3], 255);
        }
    }

    /// Whatever the lake's summer colour, and under thin snow or part of a cover (Gull Lake's 7/8 of depth 2): the sheet
    /// beside the far photo shows no edge.
    #[test]
    fn a_sheet_meets_the_photo_of_every_lake() {
        let px = (SIZE / SEEN_TEXEL_M).round() as usize;
        for (cover, depth) in [(8, 4), (8, 2), (7, 2), (8, 1), (6, 2)] {
            let mut look = lake(8);
            for row in look.field.as_mut().unwrap().s1.as_mut().unwrap()[0].iter_mut() {
                (row[1], row[2], row[3], row[4]) = (cover as f64, depth as f64, cover as f64, depth as f64);
            }
            let got = sheet(&look, &[TILE], |_| false)[0];
            assert_eq!(got[3], 255, "{cover}/8 of depth {depth}");
            look.water = Some(Array2::from_elem((px, px), WATER_STILL));
            for summer in [[40u8, 52, 56], [75, 86, 86], [60, 110, 115], [120, 125, 110]] {
                let img = Array3::from_shape_fn((px, px, 3), |(_, _, ch)| summer[ch]);
                let photo = look.apply_core(img.view(), None).expect("snow");
                let mid = photo.slice(numpy::ndarray::s![px / 2 - 30..px / 2 + 30, px / 2 - 30..px / 2 + 30, ..]);
                for ch in 0..3 {
                    let v = mid.index_axis(numpy::ndarray::Axis(2), ch);
                    let want = v.iter().map(|&x| x as f64).sum::<f64>() / v.len() as f64;
                    assert!((got[ch] as f64 - want).abs() <= 3.0, "{cover}/8 of depth {depth} over {summer:?}: {got:?}, channel {ch} is {want}");
                }
            }
        }
    }

    /// Uniform ice under patchy thin snow: small tiles side by side are all there and of one colour.
    #[test]
    fn patches_neither_open_nor_colour_a_small_tile() {
        let mut look = lake(8);
        for row in look.field.as_mut().unwrap().s1.as_mut().unwrap()[0].iter_mut() {
            (row[1], row[2], row[3], row[4]) = (4.0, 1.0, 4.0, 1.0);
        }
        let tiles: Vec<[f64; 6]> = (0..100).map(|k| [(k % 10) as f64 * 16.0 - 80.0, (k / 10) as f64 * 16.0 - 80.0, 300.0, 16.0, 0.0, 0.0]).collect();
        let got = sheet(&look, &tiles, |_| false);
        assert_eq!(got[0][3], 255);
        assert!(got.iter().all(|t| *t == got[0]), "{got:?}");
    }

    #[test]
    fn open_water_and_thin_ice_get_none() {
        for ice in [0, 2, 4] {
            assert_eq!(sheet(&lake(ice), &[TILE], |_| false), [[0; 4]], "ice {ice}");
        }
    }

    /// Bare ice (its snow too thin to be drawn) in the tile's west, deep snow on the rest: frozen all over. (The snow by
    /// the height: the tile tilted, its westmost points at 150 m, each column 100 m higher.)
    #[test]
    fn ice_without_snow_is_ice() {
        let mut look = lake(8);
        for col in [1, 3] {
            look.field.as_mut().unwrap().s1.as_mut().unwrap()[0][0][col] = 1.0;
        }
        assert_eq!(look.still_water(0.0, 0.0, 150.0, &look.seen_patches()), (1.0, 0.0, WINTER_WATER));
        let slope = -100.0 / (TILE[3] / SIDE as f64);
        assert_eq!(sheet(&look, &[[0.0, 0.0, 550.0, TILE[3], slope, 0.0]], |_| false)[0][3], 255);
        assert_eq!(sheet(&look, &[[0.0, 0.0, 150.0, TILE[3], 0.0, 0.0]], |_| false), [[0; 4]], "bare ice alone hides no water");
    }

    #[test]
    fn a_river_s_mouth_keeps_its_tile_open() {
        let (look, n) = (lake(8), SIDE * SIDE);
        let far = [-400.0, 300.0, 300.0, 64.0, 0.0, 0.0];
        let whole = sheet(&look, &[TILE, far], |_| false);
        assert_eq!(sheet(&look, &[TILE, far], |k| k < n / 10), whole, "a tenth of the first");
        assert_eq!(sheet(&look, &[TILE, far], |k| k <= n / 10), [[0; 4], whole[1]], "more: that one alone");
        assert_eq!(sheet(&look, &[TILE, far], |_| true), [[0; 4]; 2]);
    }

    #[test]
    fn the_points_lie_on_the_tilted_tile() {
        let t = Array2::from_shape_vec((1, 6), vec![10.0, 20.0, 5.0, 90.0, 0.01, -0.02]).unwrap();
        let (xs, ys, zs) = tile_points(t.view());
        assert_eq!(xs.len(), SIDE * SIDE);
        let near = |a: f64, b: f64| (a - b).abs() < 1e-9;
        assert!(near(xs[0], -30.0) && near(ys[0], -20.0) && near(zs[0], 5.0 + 0.4 - 0.8), "south-west: {} {} {}", xs[0], ys[0], zs[0]);
        assert!(near(xs[1], -20.0) && near(ys[1], -20.0), "then east");
        let mid = SIDE * SIDE / 2;
        assert!(near(xs[mid], 10.0) && near(ys[mid], 20.0) && near(zs[mid], 5.0));
    }
}
