//! A country of lakes drawn whole, from made-up photos and water shares: snowlook_selftest (the same bytes on Linux and
//! Windows) and the tests of the lakes' one water rule (pack_water, water_split).

use super::*;

/// snowcover.PARAMS (test_snowcover.py: the selftest's hash with either is one).
#[rustfmt::skip]
pub(super) const PARAMS: [f64; N_PARAMS] = [
    300.0, 0.7, 1.19, 150.0, 250.0, 3.0, 20.0, 0.4, 0.15, 1.4, 0.2, 0.2, 0.34, 0.92, 0.97, 1.0, 0.12, 0.8, 0.45, 1.04,
    236.0, 240.0, 246.0, 222.0, 225.0, 230.0, 204.0, 207.0, 212.0, 186.0, 183.0, 178.0, 0.0, 0.6, 0.85, 1.0, 1.0, 1.0, 1.0,
    4.0, 256.0, 6.0, 1.0, 0.7, 0.98, -0.012, 0.012, 250.0, -0.06, 0.0, 0.7, 0.85, 0.22, 0.38, 0.02, 0.06, 0.08, 0.2, 0.65,
    300.0, 0.55, 0.05, 0.11, 1.5, 4.0, 0.3, 0.75, 1.1, 0.35, 0.55, 400.0, 2.0, 6.0, 0.0001, 0.0004, 0.4, 0.55, 0.05, 0.1,
    700.0, 1400.0, 0.85, 138.0, 106.0, 76.0, 0.9, 0.3, 0.55,
];
const AT: (f64, f64) = (45.0, 10.0);

/// The look of a square of `size` m about AT: snow everywhere, the lakes' ice (small, wide) in eighths, the water shares v
/// (0..250, 255 no data; AT at the middle of the grid), heights u (geodetic m, a square grid over the square).
pub(super) fn country(p: SnowParams, size: f64, v: Array2<u8>, ice: (i32, i32), u: Array2<f64>) -> SnowLook {
    let (nj, ni) = v.dim();
    let m_lat = 111320.0;
    let m_lon = m_lat * AT.0.to_radians().dcos();
    let geo = |f: &dyn Fn(f64, f64) -> f64| Array2::from_shape_fn((3, 3), |(j, i)| {
        f((1.0 - j as f64) * 0.5 * size / m_lat, (i as f64 - 1.0) * 0.5 * size / m_lon)
    });
    let tables = Array3::from_shape_fn((1, 3, S1_COLS), |(_, r, q)| [150 * (r as i32 + 1), 8, 4, 8, 4, 0, ice.0, ice.1][q]);
    let counts = Array2::from_shape_fn((1, COUNTS), |(_, k)| if k == 0 { 3 } else { 0 });
    let res = 0.25;
    let (ci, cj) = (((AT.1 + 180.0) / res).floor() as i64, ((90.0 - AT.0) / res).floor() as i64);
    let field = SnowField::new(res, ci, cj, Array2::zeros((1, 1)).view(), tables.view(), counts.view()).expect("a table");
    let pack = PackGrid { v, north: AT.0 + 0.5 * nj as f64 * PACK_RES, west: AT.1 - 0.5 * ni as f64 * PACK_RES, res: PACK_RES,
                          scale: 250.0, nodata: Some(255) };
    let step = size / (u.shape()[0] - 1) as f64;
    let (gx, gy) = gradient(&u, step);
    SnowLook {
        area: (-0.5 * size, -0.5 * size, size), origin: AT, u, gx, gy, uarea: (-0.5 * size, -0.5 * size, step),
        geo: [geo(&|y, _| AT.0 + y), geo(&|_, x| AT.1 + x), geo(&|_, _| 0.0), geo(&|_, _| NO_ELA), geo(&|_, _| 0.6)],
        field: Some(field), p, road: None, leaf: None, trees: None, wsh: Some(WaterShare::new(pack)), water: None,
        ground: None,
    }
}

/// The ground under country()'s square, WOOD_LOW_M and more past it: heights of (x east, y north) m from its middle, about
/// `step` m apart.
fn ground(size: f64, step: f64, height: impl Fn(f64, f64) -> f64) -> Ground {
    let n = ((size + 480.0) / step).ceil() as usize + 1;
    let at = |k: usize| -0.5 * size - 240.0 + k as f64 * step;
    Ground::new(&Array2::from_shape_fn((n, n), |(j, i)| height(at(i), at(j))), at(0), at(0), step)
}

/// The pack cell (row, column) of a grid of dim cells in which texel (i, j) of a px texture of country() lies.
fn cell_of(size: f64, px: usize, dim: (usize, usize), i: usize, j: usize) -> (usize, usize) {
    let t = size / px as f64;
    let (y, x) = (0.5 * size - (i as f64 + 0.5) * t, (j as f64 + 0.5) * t - 0.5 * size);
    let lon = x / (111320.0 * AT.0.to_radians().dcos());
    let at = |d: f64, n: usize| (0.5 * n as f64 + d / PACK_RES).floor().clamp(0.0, n as f64 - 1.0) as usize;
    (at(-y / 111320.0, dim.0), at(lon, dim.1))
}

/// splitmix64
struct Random(u64);

impl Random {
    fn next(&mut self, m: u64) -> i64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        ((z ^ (z >> 31)) % m.max(1)) as i64
    }

    fn within(&mut self, lo: i64, hi: i64) -> i64 {
        lo + self.next((hi - lo + 1) as u64)
    }
}

/// Water shares of n x n cells: wide lakes with ragged shores and arms, ponds, a river across, the sea past the mapped coast.
fn shares(r: &mut Random, n: usize) -> Array2<u8> {
    let m = n as i64;
    let mut v = Array2::<u8>::zeros((n, n));
    let mut put = |j: i64, i: i64, x: i64| {
        if (0..m).contains(&j) && (0..m).contains(&i) {
            v[(j as usize, i as usize)] = v[(j as usize, i as usize)].max(x as u8);
        }
    };
    for _ in 0..r.within(1, 3) {
        let (j0, i0, h, w) = (r.next(n as u64), r.next(n as u64), r.within(3, 10), r.within(3, 10));
        for j in j0 - 1..=j0 + h {
            for i in i0 - 1..=i0 + w {
                let rim = j < j0 || i < i0 || j == j0 + h || i == i0 + w;
                put(j, i, if rim { r.within(0, 200) } else { r.within(225, 245) });
            }
        }
        for k in 0..r.within(0, 12) {
            put(j0 + h / 2, i0 - 1 - k, r.within(50, 230));
        }
    }
    for _ in 0..r.within(0, 12) {
        put(r.next(n as u64), r.next(n as u64), r.within(20, 250));
    }
    let row = r.next(n as u64);
    for i in 0..m {
        put(row + i / 5, i, r.within(20, 140));
    }
    if r.next(3) == 0 {
        for q in 0..m * m {
            if q % m + q / m < m / 3 {
                put(q / m, q % m, 255);
            }
        }
    }
    v
}

/// A summer photo over them: water, of a colour and a roughness, in the cells that have more than a fifth of it; fields,
/// woods and roofs elsewhere.
fn photo(r: &mut Random, size: f64, px: usize, v: &Array2<u8>) -> Array3<u8> {
    let water = [r.within(24, 60), r.within(34, 70), r.within(36, 72)];
    let rough = r.within(0, 12);
    let land = [[130, 128, 100], [44, 56, 38], [96, 104, 70], [150, 145, 138], [250, 250, 251]];
    let patches: Vec<usize> = (0..64).map(|_| r.next(land.len() as u64) as usize).collect();
    let mut out = Array3::zeros((px, px, 3));
    for i in 0..px {
        for j in 0..px {
            let wet = v[cell_of(size, px, v.dim(), i, j)] > 50;
            let base = if wet { water } else { land[patches[i * 8 / px * 8 + j * 8 / px]] };
            let light = r.within(-rough, rough);
            for ch in 0..3 {
                out[(i, j, ch)] = (base[ch] + light + r.within(-2, 2)).clamp(0, 255) as u8;
            }
        }
    }
    out
}

/// Islands in a lake: (east, north) of the middle, radius, height (m); a gentle top (no ground is as level as a lake), its
/// flanks down over a third of the radius.
type Island = (f64, f64, f64, f64);

fn island_height(islands: &[Island], x: f64, y: f64) -> f64 {
    islands.iter().fold(0.0, |h: f64, &(ex, ny, radius, top)| {
        let d = ((x - ex) * (x - ex) + (y - ny) * (y - ny)).sqrt() / radius;
        h.max(top * (3.0 * (1.0 - d)).clamp(0.0, 1.0) * (1.0 - 0.4 * d))
    })
}

/// A hash of `scenes` textures of a frozen lake with islands, wooded and not, each at two states of ice, its heights as far
/// apart as a near and as a far texture's.
fn islands(seed: u64, scenes: usize, px: usize, p: SnowParams) -> u64 {
    let mut h = crate::snow::Fnv::new();
    let mut r = Random(seed);
    for _ in 0..scenes {
        let size = [400.0, 900.0, 3000.0, 6000.0][r.next(4) as usize];     // (blocks of 8 and of 4 texels, and none: Woods)
        let v = Array2::from_shape_fn((60, 60), |(j, i)| if (18..42).contains(&j) && (20..44).contains(&i) { r.within(60, 245) } else { 0 } as u8);
        let half = (size * 0.5) as i64;
        let all: Vec<Island> = (0..9).map(|_| (r.within(-half, half) as f64, r.within(-half, half) as f64, r.within(40, 500) as f64,
                                               r.within(0, 14) as f64)).collect();
        let (water, wood, field) = ([36, 42, 50], [30, 41, 38], [130, 128, 100]);
        let img = Array3::from_shape_fn((px, px, 3), |(i, j, ch)| {
            let t = size / px as f64;
            let (x, y) = ((j as f64 + 0.5) * t - 0.5 * size, 0.5 * size - (i as f64 + 0.5) * t);
            let on = all.iter().position(|&(ex, ny, radius, _)| (x - ex) * (x - ex) + (y - ny) * (y - ny) < radius * radius);
            (match on { Some(k) if k % 4 == 3 => field, Some(_) => wood, None => water }[ch] + r.within(-6, 6)) as u8
        });
        let step = [45.0, 72.0, 88.0][r.next(3) as usize];
        for _ in 0..2 {
            let mut look = country(p, size, v.clone(), (r.next(9) as i32, r.next(9) as i32), Array2::from_elem((33, 33), 120.0));
            look.ground = Some(ground(size, step, |x, y| 120.0 + island_height(&all, x, y)));
            look.apply_core(img.view(), None).expect("snow").iter().for_each(|&x| h.add(x as i64));
        }
    }
    h.0
}

/// A hash of `scenes` textures of px texels a side, each drawn with two states of ice, some of them with a map's water mask.
fn selftest(seed: u64, scenes: usize, px: usize, p: SnowParams) -> u64 {
    let mut h = crate::snow::Fnv::new();
    let mut r = Random(seed);
    for k in 0..scenes {
        let size = [3000.0, 12000.0, 30000.0][r.next(3) as usize];
        let v = shares(&mut r, 90);
        let img = photo(&mut r, size, px, &v);
        // (a plain, or hills with the water in the valley)
        let (rise, sag) = (r.next(3) as f64 * 40.0, r.within(1, 20) as f64);
        let u = Array2::from_shape_fn((17, 17), |(j, i)| {
            let (y, x) = (j as f64 / 8.0 - 1.0, i as f64 / 8.0 - 1.0);
            180.0 + rise * y * y + sag * x * y
        });
        let mask = Array2::from_shape_fn((px, px), |(i, j)| (i * 4 / px + j * 3 / px) as u8 % 4);
        for _ in 0..2 {
            let mut look = country(p, size, v.clone(), (r.next(9) as i32, r.next(9) as i32), u.clone());
            look.water = (k % 4 == 3).then(|| mask.clone());
            match look.apply_core(img.view(), None) {
                Some(out) => out.iter().for_each(|&x| h.add(x as i64)),
                None => h.add(-1),
            }
        }
    }
    h.0
}

/// selftest and islands for test_snowcover.py and Wine; params: snowcover.PARAMS (None: the copy here).
#[pyfunction]
#[pyo3(signature = (seed, scenes, px, params=None))]
pub fn snowlook_selftest(seed: u64, scenes: usize, px: usize, params: Option<Vec<f64>>) -> PyResult<u64> {
    let p = SnowParams::from_slice(params.as_deref().unwrap_or(&PARAMS))?;
    Ok(both(seed, scenes, px.clamp(2, 1024), p))
}

/// (lake, body) of the water share pack's cells (WaterShare), for the tests and the lakes' measuring scripts.
#[pyfunction]
pub fn snow_water_grids<'py>(py: Python<'py>, wsh: PackGridArg<'py>) -> PyResult<(Bound<'py, PyArray2<u8>>, Bound<'py, PyArray2<u8>>)> {
    let g = WaterShare::new(pack_grid(Some(wsh))?.expect("a grid"));
    Ok((g.lake.into_pyarray(py), g.body.into_pyarray(py)))
}

/// A hash of `scenes` textures of a narrow lake across the window and a wide one with an arm, the small lakes' ice and the
/// wide ones' as far apart as they come, and of the grids they are drawn from.
fn narrow(seed: u64, scenes: usize, px: usize, p: SnowParams) -> u64 {
    let mut h = crate::snow::Fnv::new();
    let mut r = Random(seed);
    for k in 0..scenes {
        let size = [6000.0, 12000.0][k % 2];
        let mut v = Array2::<u8>::zeros((90, 90));
        let (mut j, long) = (r.within(38, 46), r.within(15, 50));
        for i in 45 - long / 2..45 + (long + 1) / 2 {
            for (q, x) in [(j - 1, r.within(0, 120)), (j, r.within(150, 250)), (j + 1, r.within(60, 220))] {
                v[(q as usize, i as usize)] = x as u8;
            }
            j += r.within(-1, 1);
        }
        let (at, arm) = (r.within(20, 34) as usize, r.within(4, 40) as usize);
        for i in at..at + 9 + arm {
            let rows = if i < at + 9 { 56..65 } else { 59..60 + r.next(2) as usize };
            rows.for_each(|j| v[(j, i)] = r.within(200, 250) as u8);
        }
        let img = photo(&mut r, size, px, &v);
        for ice in [(0, 8), (8, r.within(0, 8) as i32)] {
            let look = country(p, size, v.clone(), ice, Array2::from_elem((17, 17), 240.0));
            let water = look.wsh.as_ref().expect("a pack");
            water.lake.iter().chain(&water.body).for_each(|&x| h.add(x as i64));
            look.apply_core(img.view(), None).expect("snow").iter().for_each(|&x| h.add(x as i64));
        }
    }
    h.0
}

fn both(seed: u64, scenes: usize, px: usize, p: SnowParams) -> u64 {
    selftest(seed, scenes, px, p) ^ islands(seed, scenes, px, p).rotate_left(17) ^ narrow(seed, scenes, px, p).rotate_left(34)
}

#[cfg(test)]
mod tests {
    use super::*;

    const PX: usize = 256;
    const N: usize = 60;
    const FIELD: [u8; 3] = [130, 128, 100];

    fn params() -> SnowParams {
        SnowParams::from_slice(&PARAMS).unwrap()
    }

    fn draw(size: f64, v: &Array2<u8>, ice: i32, img: &Array3<u8>) -> Array3<u8> {
        let look = country(params(), size, v.clone(), (ice, ice), Array2::from_elem((33, 33), 300.0));
        look.apply_core(img.view(), None).expect("snow")
    }

    /// The photo of texel (i, j) in pack cell (row, column) by a function.
    fn paint(size: f64, mut f: impl FnMut((usize, usize), (usize, usize)) -> [u8; 3]) -> Array3<u8> {
        let mut out = Array3::zeros((PX, PX, 3));
        for i in 0..PX {
            for j in 0..PX {
                for (ch, x) in f(cell_of(size, PX, (N, N), i, j), (i, j)).into_iter().enumerate() {
                    out[(i, j, ch)] = x;
                }
            }
        }
        out
    }

    fn top(a: &Array3<u8>, i: usize, j: usize) -> i32 {
        (0..3).map(|ch| a[(i, j, ch)] as i32).max().unwrap()
    }

    /// The pack's own share of water at each texel, as the kernel blends it.
    fn shares_of(size: f64, v: &Array2<u8>) -> Array2<f64> {
        let look = country(params(), size, v.clone(), (8, 8), Array2::from_elem((33, 33), 300.0));
        let t = size / PX as f64;
        Array2::from_shape_fn((PX, PX), |(i, j)| {
            let (y, x) = (0.5 * size - (i as f64 + 0.5) * t, (j as f64 + 0.5) * t - 0.5 * size);
            let lon = AT.1 + x / (111320.0 * AT.0.to_radians().dcos());
            look.wsh.as_ref().unwrap().grid.at(AT.0 + y / 111320.0, lon).unwrap().0
        })
    }

    /// (the pack's cells whose middle texels f names)
    fn mean(a: &Array3<u8>, size: f64, f: impl Fn((usize, usize)) -> bool) -> f64 {
        let (mut sum, mut n) = (0.0, 0.0);
        for i in 0..PX {
            for j in 0..PX {
                if f(cell_of(size, PX, (N, N), i, j)) {
                    (sum, n) = (sum + top(a, i, j) as f64, n + 1.0);
                }
            }
        }
        assert!(n > 0.0);
        sum / n
    }

    #[test]
    fn one_water_decision() {
        let mut r = Random(3);
        let mut q = || r.next(1001) as f64 / 1000.0;
        for _ in 0..20000 {
            let (share, near, body) = (q(), q(), q());
            let mut photo = || WaterPhoto { dim: q(), hue: q(), gr: q() * 0.3 - 0.1, gb: q() * 0.3 - 0.1, cvar: q() * 0.3, rel: q() * 1.5 };
            let (water, lake, still) = pack_water(share, near, body, &photo());
            assert_eq!(still, pack_water(share, near, body, &photo()).2, "a lake by its body, whatever the photo shows");
            assert!((0.0..=1.0).contains(&water) && (water..=1.0).contains(&lake) && (0.0..=1.0).contains(&still));
            let frozen = q();
            let (ice, open) = water_split(water, lake, still, frozen);
            assert!(ice >= 0.0 && open >= 0.0 && ice + open <= 1.0 + 1e-12);
            assert!(ice + open >= water - 1e-12, "water that is neither ice nor open");
            assert!(open <= water && (still * frozen < 1.0 || open == 0.0));
            assert_eq!(water_split(water, lake, 1.0, 1.0), (lake, 0.0), "a frozen lake has no open water");
            assert_eq!(water_split(water, lake, 0.0, 1.0), (0.0, water), "a river no ice");
            // a wood in it (Ground::wood takes it off the lake): the less ice for it, the open water as it was
            let (less, same) = water_split(water, lake * (1.0 - q()), still, frozen);
            assert!(less <= ice && same == open);
        }
    }

    /// (a random country of lakes alone, its shore cells of any share, and a rough water photo over every wet cell)
    fn lakes(r: &mut Random, size: f64) -> (Array2<u8>, Array3<u8>) {
        let mut v = Array2::<u8>::zeros((N, N));
        for (j0, i0) in [(20, 20), (20, 33), (33, 20), (33, 33)] {
            let (h, w) = (r.within(5, 8) as usize, r.within(5, 8) as usize);
            for j in j0 - 1..=j0 + h {
                for i in i0 - 1..=i0 + w {
                    let rim = j < j0 || i < i0 || j == j0 + h || i == i0 + w;
                    v[(j, i)] = if rim { r.within(75, 200) } else { r.within(235, 245) } as u8;
                }
            }
        }
        let red = r.within(26, 44);
        let base = [red, red + r.within(3, 9), red + r.within(2, 16)];
        let rough = r.within(0, 10);
        let img = paint(size, |c, _| {
            let light = r.within(-rough, rough);
            if v[c] == 0 { FIELD } else { base.map(|x| (x + light) as u8) }
        });
        (v, img)
    }

    #[test]
    fn full_ice_leaves_no_dark_water() {
        let mut r = Random(11);
        for round in 0..12 {
            let size = [6000.0, 12000.0][round % 2];
            let (v, img) = lakes(&mut r, size);
            let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
            let snow = mean(&frozen, size, |c| v[c] == 0) as i32;
            assert!(snow > 220, "{snow}");
            let (mut wet, share) = (0, shares_of(size, &v));
            for i in 0..PX {
                for j in 0..PX {
                    // (as dark as open water is drawn: wholly water; what a cell with less of it has is as likely a
                    // wood's shade: a_wood_s_shade_beside_a_lake_is_no_ice)
                    if top(&open, i, j) * 2 < top(&img, i, j) && share[(i, j)] > LAKE_SOME.1 + 0.02 {
                        wet += 1;
                        assert!(top(&frozen, i, j) > snow - 30, "round {round}, texel {i} {j}: photo {}, open {}, frozen {}, snow {snow}",
                                top(&img, i, j), top(&open, i, j), top(&frozen, i, j));
                    }
                }
            }
            assert!(wet > PX * PX / 10, "{wet}");
        }
    }

    #[test]
    fn ice_never_darkens() {
        let mut r = Random(5);
        for round in 0..10 {
            let size = [3000.0, 12000.0][round % 2];
            let v = shares(&mut r, N);
            let img = photo(&mut r, size, PX, &v);
            let mut last = draw(size, &v, 0, &img);
            for ice in [2, 4, 6, 8] {
                let now = draw(size, &v, ice, &img);
                for (q, &x) in now.indexed_iter() {
                    assert!(x >= last[q], "round {round}, ice {ice}, {q:?}: {} to {x}, photo {}", last[q], img[q]);
                }
                last = now;
            }
        }
        // (woods, fields and green water in cells that are all water: drawn as the open lake, then as they are. With the crowns
        // in one sum with the open water dark green ones fell by up to 8 levels)
        let colours: [[i64; 3]; 8] = [[21, 47, 25], [44, 56, 38], [30, 41, 38], [88, 78, 64], [60, 100, 96], [70, 96, 72], [30, 40, 60], [130, 128, 100]];
        let full = Array2::from_elem((N, N), 250u8);
        for size in [800.0, 4000.0, 16000.0] {
            let patches: Vec<usize> = (0..256).map(|_| r.next(colours.len() as u64) as usize).collect();
            let img = Array3::from_shape_fn((PX, PX, 3), |(i, j, ch)| {
                (colours[patches[i / 16 * 16 + j / 16]][ch] + (i * 7 + j * 13) as i64 % 9 - 4) as u8
            });
            let states: Vec<_> = (0..=8).map(|ice| draw(size, &full, ice, &img)).collect();
            for (ice, two) in states.windows(2).enumerate() {
                for (q, &x) in two[1].indexed_iter() {
                    assert!(x >= two[0][q], "all water, {size} m, ice {ice}, {q:?}: {} to {x}, photo {}", two[0][q], img[q]);
                }
            }
        }
        // (one colour each: a wooded shore that rises out of its cells, and green water near the sea's level, no still water)
        for (share, rise, base, colour) in [(150u8, 0.1, 300.0, [10u8, 32, 20]), (150, 0.1, 1500.0, [30, 41, 38]), (250, 0.0, 1.0, [10, 32, 27])] {
            let size = 256.0;
            let img = Array3::from_shape_fn((PX, PX, 3), |(_, _, ch)| colour[ch]);
            let height = |x: f64| base + rise * x;
            let states: Vec<_> = (0..=8).map(|ice| {
                let u = Array2::from_shape_fn((33, 33), |(_, i)| height(i as f64 * 8.0 - 128.0));
                let mut look = country(params(), size, Array2::from_elem((N, N), share), (ice, ice), u);
                look.ground = Some(ground(size, 8.0, |x, _| height(x)));
                look.apply_core(img.view(), None).expect("snow")
            }).collect();
            for (ice, two) in states.windows(2).enumerate() {
                for (q, &x) in two[1].indexed_iter() {
                    assert!(x >= two[0][q], "{colour:?}, ice {ice}, {q:?}: {} to {x}", two[0][q]);
                }
            }
        }
    }

    #[test]
    fn a_photo_s_seam_over_a_lake_shows_no_more_under_thin_ice() {
        // one lake, two photos: this blue is water by the first rule (pack_water), that only by the lake's, and its texels are as
        // green as crowns
        for ice in 0..=8 {
            let [a, b] = [[29u8, 50, 47], [29, 50, 56]].map(|c| {
                let img = Array3::from_shape_fn((PX, PX, 3), |(_, _, ch)| c[ch]);
                let look = country(params(), 256.0, Array2::from_elem((N, N), 250), (ice, ice), Array2::from_elem((33, 33), 1260.0));
                look.apply_core(img.view(), None).expect("snow")
            });
            let most = a.iter().zip(b.iter()).map(|(&x, &y)| x.abs_diff(y)).max().unwrap();
            assert!(most <= 9, "ice {ice}: {most} apart, the photos 9");
        }
    }

    /// A road texel looks the same whatever the lakes' ice is, by every rule that finds water: the map's mask, the pack's
    /// shares, the photo and the heights (no pack); with crowns, bare stands and a wood in the lake about it. Over the
    /// map's lakes it is the photo's own (a bridge, a causeway), as before there was any ice.
    #[test]
    fn a_road_over_a_lake_takes_no_ice() {
        let mut r = Random(41);
        let (mut iced, mut kept) = ([0usize; 3], 0);
        for round in 0..36 {
            let (rule, size) = (round % 3, [600.0, 3000.0, 12000.0][round / 3 % 3]);
            let v = shares(&mut r, N);
            let img = photo(&mut r, size, PX, &v);
            let road = Array2::from_shape_fn((PX, PX), |(i, j)| if (i / 8 + j / 8) % 2 == 0 {
                1 + ((i / 16 * 5 + j / 16) % ROAD_SLOTS) as u8 } else { 0 });
            let mask = Array2::from_shape_fn((PX, PX), |(i, j)| ((i / 32 + j / 64) % 4) as u8);
            // (hydro-flattened lakes in hilly ground: what the rule without a pack goes by)
            let u = Array2::from_shape_fn((65, 65), |(j, i)| if (j / 16 + i / 16) % 2 == 0 { 300.0 } else {
                300.0 + ((j * 7 + i * 3) % 16) as f64 });
            let look = |ice: (i32, i32)| {
                let mut look = country(params(), size, v.clone(), ice, u.clone());
                for s in look.field.as_mut().unwrap().road.iter_mut() {
                    for (k, x) in s.iter_mut().enumerate().take(ROAD_SLOTS) {
                        *x = (k % 9) as f64 / 8.0;
                    }
                }
                match rule {
                    0 => look.water = Some(mask.clone()),
                    2 => look.wsh = None,
                    _ => {}
                }
                look.ground = Some(ground(size, size / 64.0, |x, y| if x * y > 0.0 { 300.0 } else { 325.0 }));
                look.road = Some(road.clone());
                look.apply_core(img.view(), None).expect("snow")
            };
            let open = look((0, 0));
            for ice in [(8, 0), (0, 8), (3, 5), (8, 8)] {
                let now = look(ice);
                for (q, &x) in now.indexed_iter() {
                    let at = (q.0, q.1);
                    if road[at] == 0 {
                        iced[rule] += (x != open[q]) as usize;
                        continue;
                    }
                    assert_eq!(x, open[q], "round {round}, rule {rule}, ice {ice:?}, {q:?}, mask {}", mask[at]);
                    if rule == 0 && mask[at] == WATER_STILL {
                        assert_eq!(x, img[q], "round {round}, {q:?}: not the photo's own");
                        kept += 1;
                    }
                }
            }
        }
        assert!(kept > 10_000 && iced.iter().all(|&n| n > 10_000), "{kept} {iced:?}");
    }

    /// The review's witness (icemerge1.txt, P2-1): a grey texel in road slot 3 on a mapped lake, no pack, one S1 row.
    #[test]
    fn a_causeway_does_not_whiten_with_the_lake() {
        let img = Array3::from_elem((PX, PX, 3), 100u8);
        for road in [3u8, 0] {
            let drawn: Vec<[u8; 3]> = [0, 8].iter().map(|&small| {
                let mut look = country(params(), 600.0, Array2::zeros((N, N)), (small, 0), Array2::from_elem((33, 33), 150.0));
                look.field.as_mut().unwrap().road[0][2] = 1.0;
                (look.wsh, look.water) = (None, Some(Array2::from_elem((PX, PX), WATER_STILL)));
                look.road = Some(Array2::from_elem((PX, PX), road));
                let out = look.apply_core(img.view(), None).unwrap_or_else(|| img.clone());
                [0, 1, 2].map(|ch| out[(PX / 2, PX / 2, ch)])
            }).collect();
            if road > 0 {
                assert_eq!(drawn, [[100; 3]; 2]);
            } else {
                // (white as a field: PARAMS' fresh snow, 236 240 246, times 1.04)
                assert_eq!(drawn, [[45, 45, 45], [245, 250, 255]], "the lake beside it");
            }
        }
    }

    #[test]
    fn a_part_water_shore_is_white() {
        // a lake, its shore cells 0.3 to 0.6 water; the photo's water there greenish and rough, as a real shore's is
        let size = 8000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) {
            (25..=34, 25..=34) => 240,
            (24, 24..=35) => 75,
            (35, 24..=35) => 100,
            (25..=34, 24) => 125,
            (25..=34, 35) => 150,
            _ => 0,
        });
        let mut r = Random(2);
        let img = paint(size, |c, _| {
            let light = r.within(-7, 7);
            if v[c] == 0 { FIELD } else { [38, 46, 42].map(|x| (x + light) as u8) }
        });
        let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
        let share = shares_of(size, &v);
        // (the plan's rule: of the texels with 0.3 of water or more, dark without ice, at most a twentieth stays dark)
        let (mut shore, mut dark) = (0, 0);
        for i in 0..PX {
            for j in 0..PX {
                if (0.3..0.6).contains(&share[(i, j)]) && top(&open, i, j) < 90 {
                    (shore, dark) = (shore + 1, dark + (top(&frozen, i, j) < 110) as usize);
                }
            }
        }
        assert!(shore > 3000 && dark * 20 <= shore, "{dark} of {shore}");
        assert!(mean(&frozen, size, |c| v[c] == 240) > mean(&frozen, size, |c| v[c] == 0) - 20.0);
    }

    #[test]
    fn a_green_pond_freezes() {
        // ponds of 0.55 to 0.75 water, as dark as a wood in the summer photo and as green as blue-green water is
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) { (28..=29, 28..=30) => 185, (33, 33) => 140, _ => 0 });
        let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [33, 49, 48] });
        let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
        let mean = |a: &Array3<u8>, share: u8| mean(a, size, |c| v[c] == share);
        assert!(mean(&open, 185) < 110.0);
        assert!(mean(&frozen, 185) > mean(&frozen, 0) - 40.0, "{} {}", mean(&frozen, 185), mean(&frozen, 0));
    }

    #[test]
    fn a_wood_s_shade_beside_a_lake_is_no_ice() {
        // smooth and dark, in cells without water that touch the lake's: as with the lake open
        let size = 8000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| if (25..=34).contains(&j) && (25..=34).contains(&i) { 240 } else { 0 });
        let img = paint(size, |c, _| if v[c] == 0 && c.1 < 25 { [40, 46, 44] } else { [36, 42, 52] });
        let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
        let shade = |c: (usize, usize)| (26..=33).contains(&c.0) && c.1 == 24;
        let half = |a: &Array3<u8>| {
            // (the half of the cell away from the lake, whose own share is none)
            let cols: Vec<usize> = (0..PX).filter(|&j| shade(cell_of(size, PX, (N, N), PX / 2, j))).collect();
            (0..PX).filter(|&i| shade((cell_of(size, PX, (N, N), i, 0).0, 24)))
                .flat_map(|i| cols[..cols.len() / 2].iter().map(move |&j| (i, j))).map(|(i, j)| top(a, i, j)).collect::<Vec<_>>()
        };
        assert!(!half(&open).is_empty());
        assert_eq!(half(&open), half(&frozen));
    }

    #[test]
    fn a_bay_of_part_cells_has_no_cut() {
        // a wide lake and west of it its bay, 0.89, 0.77, 0.45, 0.43 and 0.27 water (a bay in Jyvaskyla in JRC's data)
        let bay = [(25, 222), (24, 192), (23, 112), (22, 107), (21, 67)];
        let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) {
            (26..=33, 26..=36) => 240,
            (30, i) => bay.iter().find(|b| b.0 == i).map_or(0, |b| b.1),
            _ => 0,
        });
        let size = 8000.0;
        let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [36, 42, 52] });
        let frozen = draw(size, &v, 8, &img);
        let row: Vec<usize> = (0..PX).filter(|&i| cell_of(size, PX, (N, N), i, 0).0 == 30).collect();
        let i = row[row.len() / 2];
        let inside: Vec<usize> = (0..PX).filter(|&j| (22..=30).contains(&cell_of(size, PX, (N, N), i, j).1)).collect();
        for w in inside.windows(4) {
            let step = (top(&frozen, i, w[3]) - top(&frozen, i, w[0])).abs();
            assert!(step <= 40, "texels {} to {}: {} to {}", w[0], w[3], top(&frozen, i, w[0]), top(&frozen, i, w[3]));
        }
        assert!(inside.iter().all(|&j| top(&frozen, i, j) > 180));
    }

    #[test]
    fn a_photo_seam_is_no_line() {
        // a lake whose cells are 0.86 water; its photo two scenes, a line of a third colour where they meet (Gull Lake)
        let v = Array2::from_shape_fn((N, N), |(j, i)| if (22..=37).contains(&j) && (22..=37).contains(&i) { 215 } else { 0 });
        let size = 5000.0;
        let img = paint(size, |_, (_, j)| if j < PX / 2 { [34, 42, 52] } else if j == PX / 2 { [107, 113, 110] } else { [44, 50, 54] });
        let frozen = draw(size, &v, 8, &img);
        for i in PX / 4..PX * 3 / 4 {
            for j in PX / 2 - 3..PX / 2 + 4 {
                let beside = top(&frozen, i, j - 1).min(top(&frozen, i, j + 1));
                assert!(top(&frozen, i, j) > beside - 40, "{i} {j}: {} beside {beside}", top(&frozen, i, j));
            }
        }
    }

    #[test]
    fn a_river_into_a_lake_is_open_past_two_cells() {
        for (share, wide) in [(110u8, 1usize), (150, 1), (90, 2)] {
            // (a lake to column 25, a river of `wide` rows from there to the window's edge)
            let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) {
                (24..=35, 14..=25) => 240,
                (j, 26..) if (30..30 + wide).contains(&j) => share,
                _ => 0,
            });
            let grid = PackGrid { v: v.clone(), north: 0.0, west: 0.0, res: PACK_RES, scale: 250.0, nodata: Some(255) };
            let body = WaterShare::new(grid).body;
            let still = |i: usize| body[(30, i)] as f64 / 250.0 > PACK_LAKE.0;
            assert!(still(25));
            // (cells more than half water are an arm for ARM_CELLS more)
            let from = if share as f64 / 250.0 >= ARM_SHARE { 28 + ARM_CELLS } else { 28 };
            assert!((from..N).all(|i| !still(i)), "{share}: {:?}", body.row(30));
            if from > 28 {
                continue;
            }
            let size = 9000.0;
            let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [38, 46, 52] });
            let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
            for i in 0..PX {
                for j in 0..PX {
                    if cell_of(size, PX, (N, N), i, j).1 > 28 {
                        assert!((0..3).all(|ch| open[(i, j, ch)] == frozen[(i, j, ch)]), "{share}: texel {i} {j}");
                    }
                }
            }
        }
    }

    #[test]
    fn bays_ponds_and_rivers() {
        let of = |put: &dyn Fn(usize, usize) -> u8| WaterShare::new(PackGrid {
            v: Array2::from_shape_fn((N, N), |(j, i)| put(j, i)), north: 0.0, west: 0.0, res: PACK_RES, scale: 250.0, nodata: Some(255) });
        // a bay of 0.4 beside a lake: the wide lake's, ice too; the same water past a box of eight cells is a river's
        for (cells, bay) in [(6usize, true), (7, true), (39, false)] {
            let g = of(&|j, i| match (j, i) { (20..=30, 10..=20) => 240, (25, i) if i > 20 && i <= 20 + cells => 100, _ => 0 });
            let end = 20 + cells.min(9);
            assert_eq!(g.body[(25, end)] == 240, bay, "{cells}");
            assert_eq!(g.lake[(25, end)] as usize, 230 - 3 * (end - 22), "{cells}: the wide lake's ice, less a cell");
        }
        // beside a pond it is no bay
        let g = of(&|j, i| match (j, i) { (25, 20 | 21) => 240, (25, 22..=32) => 100, _ => 0 });
        assert!((24..=32).all(|i| g.body[(25, i)] < 75), "{:?}", g.body.row(25));
    }

    #[test]
    fn the_sea_stays_open_under_ice() {
        // the pack's cells past the mapped coast (no data: the sea), and a mapped coast whose ground is at the sea's level:
        // as wide as any lake, but with the hardest frost as dark as without; the same water 300 m up is a lake
        let size = 8000.0;
        let img = paint(size, |c, _| if c.1 < 28 { FIELD } else { [36, 42, 52] });
        for (share, height, sea) in [(255u8, 300.0, true), (240, 1.0, true), (240, 300.0, false)] {
            let v = Array2::from_shape_fn((N, N), |(_, i)| if i < 28 { 0 } else { share });
            let at = |ice: i32| {
                let look = country(params(), size, v.clone(), (ice, ice), Array2::from_elem((33, 33), height));
                look.apply_core(img.view(), None).expect("snow")
            };
            let (open, frozen) = (at(0), at(8));
            let water = |a: &Array3<u8>| mean(a, size, |c| c.1 > 30);
            assert!(water(&open) < 60.0);
            if sea {
                // (not one texel of the sea itself; at the coast, where its cells fade out under the photo, hardly)
                let far = |least: usize| open.indexed_iter().zip(&frozen).filter(|&(((i, j, _), _), _)| cell_of(size, PX, (N, N), i, j).1 >= least)
                    .map(|((_, &a), &b)| a.abs_diff(b)).max().unwrap();
                assert_eq!(far(30), 0, "cells of {share} at {height} m");
                assert!(far(0) < 6, "cells of {share} at {height} m: {} at the coast", far(0));
            } else {
                assert!(water(&frozen) > 200.0);
            }
        }
    }

    const WOOD: [u8; 3] = [30, 41, 38];         // (a wood on Haukivesi's islands: as dark as its water, a little greener)
    const WATER: [u8; 3] = [36, 42, 52];

    /// A lake of cells `share` with these islands, of colour `wood`, drawn with this ice; map: as the map's water mask says of it all.
    fn lake_with(islands: &[Island], share: u8, ice: i32, wood: [u8; 3], step: f64, map: Option<u8>) -> Array3<u8> {
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| if j > 20 && j < 40 && i > 15 && i < 45 { share } else { 0 });
        let t = size / PX as f64;
        let img = paint(size, |c, (i, j)| {
            let (x, y) = ((j as f64 + 0.5) * t - 0.5 * size, 0.5 * size - (i as f64 + 0.5) * t);
            if v[c] == 0 { FIELD } else if island_height(islands, x, y) > 0.0 { wood } else { WATER }
        });
        let mut look = country(params(), size, v, (ice, ice), Array2::from_elem((33, 33), 120.0));
        look.ground = Some(ground(size, step, |x, y| 120.0 + island_height(islands, x, y)));
        look.water = map.map(|m| Array2::from_elem((PX, PX), m));
        look.apply_core(img.view(), None).expect("snow")
    }

    /// The texel of (east, north) m from the middle of lake_with's texture.
    fn texel(x: f64, y: f64) -> (usize, usize) {
        let t = 6000.0 / PX as f64;
        (((3000.0 - y) / t) as usize, ((x + 3000.0) / t) as usize)
    }

    #[test]
    fn a_wooded_island_stays_wood() {
        let islands = [(-900.0, 400.0, 200.0, 6.0), (700.0, -500.0, 350.0, 12.0)];
        for share in [130, 200, 240] {
            for step in [45.0, 60.0] {
                let frozen = lake_with(&islands, share, 8, WOOD, step, None);
                let land = lake_with(&islands, share, 8, WOOD, step, Some(WATER_LAND));
                let (lake, snow) = (texel(0.0, 1500.0), top(&frozen, 2, 2));
                assert!(top(&frozen, lake.0, lake.1) > snow - 30, "the lake is white: {}", top(&frozen, lake.0, lake.1));
                for (x, y, _, _) in islands {
                    for (dx, dy) in [(0.0, 0.0), (80.0, 0.0), (0.0, -80.0)] {
                        let (i, j) = texel(x + dx, y + dy);
                        assert!((0..3).all(|ch| frozen[(i, j, ch)].abs_diff(land[(i, j, ch)]) <= 3), "share {share}, {x} {y}: as any wood");
                        assert!(top(&frozen, i, j) < top(&frozen, lake.0, lake.1) - 60, "{}", top(&frozen, i, j));
                    }
                }
            }
        }
    }

    #[test]
    fn a_low_island_stays_ice() {
        // (reeds, a shoal, or what the heights do not know: pale in a white lake, never a dark hole in it)
        let low = [(-900.0, 400.0, 200.0, 1.5), (700.0, -500.0, 350.0, 2.0)];
        let frozen = lake_with(&low, 200, 8, WOOD, 45.0, None);
        for (x, y, _, _) in low {
            let (i, j) = texel(x, y);
            assert!(top(&frozen, i, j) > top(&frozen, 2, 2) - 60, "{}", top(&frozen, i, j));
        }
        // ... and so do high ones as blue as the water (the photo's water beside a steep shore), and all where the heights
        // are too far apart to tell
        let high = [(-900.0, 400.0, 200.0, 6.0)];
        let (i, j) = texel(-900.0, 400.0);
        for (colour, step) in [([36, 44, 56], 45.0), (WOOD, 120.0)] {
            let frozen = lake_with(&high, 200, 8, colour, step, None);
            assert!(top(&frozen, i, j) > top(&frozen, 2, 2) - 60, "{colour:?} {step}: {}", top(&frozen, i, j));
        }
    }

    #[test]
    fn a_green_lake_has_no_dark_ring() {
        // algae: as green as a wood, to its shores; round it fields rising 5 m in 100 m
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) {
            (26..=33, 26..=33) => 240,
            (25..=34, 25..=34) => 130,
            _ => 0,
        });
        let t = size / PX as f64;
        let m_lon = 111320.0 * AT.0.to_radians().dcos();
        // (how far a point is outside the lake: it ends in the middle of its outer cells)
        let out = move |x: f64, y: f64| (x.abs() - 4.5 * PACK_RES * m_lon).max(y.abs() - 4.5 * PACK_RES * 111320.0).max(0.0);
        let paint_it = |lake: [u8; 3]| paint(size, |_, (i, j)| {
            if out((j as f64 + 0.5) * t - 0.5 * size, 0.5 * size - (i as f64 + 0.5) * t) > 0.0 { FIELD } else { lake }
        });
        let mut look = country(params(), size, v.clone(), (8, 8), Array2::from_elem((33, 33), 120.0));
        let (img, blue) = (paint_it([33, 49, 48]), paint_it(WATER));
        let bare = look.apply_core(img.view(), None).expect("snow");
        look.ground = Some(ground(size, 45.0, |x, y| 120.0 + 0.05 * out(x, y)));
        let frozen = look.apply_core(img.view(), None).expect("snow");
        assert_eq!(frozen, bare, "flat water is ice whatever its colour");
        // ... and to its shores and round them nowhere much darker than a blue one: but in its last two texels, whose 5 x 5
        // take in the field (LAKE_GB), and at its four corners, mostly land by their 3 x 3 cells: hardly a lake there
        let blue = look.apply_core(blue.view(), None).expect("snow");
        for i in 0..PX {
            for j in 0..PX {
                let c = cell_of(size, PX, (N, N), i, j);
                let (x, y) = ((j as f64 + 0.5) * t - 0.5 * size, 0.5 * size - (i as f64 + 0.5) * t);
                let edge = out(x, y) == 0.0 && out(x + 2.0 * t * x.signum(), y + 2.0 * t * y.signum()) > 0.0;
                if edge || [25, 26, 33, 34].contains(&c.0) && [25, 26, 33, 34].contains(&c.1) {
                    continue;
                }
                assert!(top(&frozen, i, j) > top(&blue, i, j) - 40, "texel {i} {j}: {}, blue {}", top(&frozen, i, j), top(&blue, i, j));
            }
        }
    }

    #[test]
    fn a_green_lake_above_a_dam_has_no_dark_band() {
        // (a pond over a lower one, a reservoir: its own water stands 8 m above the lowest ground near it)
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, i)| if (20..40).contains(&j) && (15..45).contains(&i) { 240 } else { 0 });
        let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [33, 49, 48] });
        let mut look = country(params(), size, v, (8, 8), Array2::from_elem((33, 33), 120.0));
        look.ground = Some(ground(size, 45.0, |x, _| if x < 0.0 { 120.0 } else { 112.0 }));
        let frozen = look.apply_core(img.view(), None).expect("snow");
        let t = size / PX as f64;
        for j in 0..PX {
            let x = (j as f64 + 0.5) * t - 0.5 * size;
            if !(-1000.0..1000.0).contains(&x) || (-95.0..5.0).contains(&x) {        // (the dam itself, two heights wide)
                continue;
            }
            assert!(top(&frozen, PX / 2, j) > 200, "{x:.0} m from the dam: {}", top(&frozen, PX / 2, j));
        }
    }

    #[test]
    fn an_open_lake_and_a_river_ask_for_no_wood() {
        let islands = [(-900.0, 400.0, 200.0, 6.0)];
        assert_eq!(lake_with(&islands, 200, 0, WOOD, 45.0, None), lake_with(&islands, 200, 0, WOOD, 120.0, None));
        // a river of 0.4 water through wooded banks 10 m up: no still water, so nothing asks
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, _)| if j == 30 { 100 } else { 0 });
        let img = paint(size, |c, _| if v[c] == 0 { WOOD } else { WATER });
        let mut look = country(params(), size, v, (8, 8), Array2::from_elem((33, 33), 120.0));
        let before = look.apply_core(img.view(), None).expect("snow");
        look.ground = Some(ground(size, 45.0, |_, y| 120.0 + (y.abs() * 0.1).min(10.0)));
        assert_eq!(look.apply_core(img.view(), None).expect("snow"), before);
    }

    const TEAL: [u8; 3] = [60, 84, 87];         // (Seneca Lake in the finished photos: G - R 0.094)
    const PALE: [u8; 3] = [120, 190, 195];      // (a glacial lake: brighter than any dark water)
    const SAND: [u8; 3] = [190, 182, 160];

    /// A lake 24 cells high and wide of `full` cells in a rim of `rim` ones, all its water of one colour, fields round it.
    fn coloured(full: u8, rim: u8, water: [u8; 3]) -> (Array2<u8>, Array3<u8>) {
        let inside = |k: usize, by: usize| (18 + by..42 - by).contains(&k);
        let v = Array2::from_shape_fn((N, N), |(j, i)| {
            if inside(j, 1) && inside(i, 1) { full } else if inside(j, 0) && inside(i, 0) { rim } else { 0 }
        });
        let img = paint(9000.0, |c, _| if v[c] == 0 { FIELD } else { water });
        (v, img)
    }

    #[test]
    fn a_teal_lake_is_open_water() {
        // its cells' water to the shore, darker than the photo's as open water is in winter; frozen it is white
        for rim in [130u8, 180, 220] {
            let (v, img) = coloured(243, rim, TEAL);
            let (open, frozen) = (draw(9000.0, &v, 0, &img), draw(9000.0, &v, 8, &img));
            for share in [243, rim] {
                let of = |a: &Array3<u8>| mean(a, 9000.0, |c| v[c] == share);
                assert!(of(&open) < if share == 243 { 60.0 } else { 90.0 }, "{share} of rim {rim}: {}", of(&open));
                assert!(of(&frozen) > 200.0, "{share} of rim {rim}: {}", of(&frozen));
            }
            assert!(mean(&open, 9000.0, |c| v[c] == 0) > 200.0, "the fields are white");
        }
    }

    #[test]
    fn a_full_cell_is_water_whatever_its_colour() {
        for water in [PALE, TEAL, [99, 128, 113], [235, 236, 238]] {
            let (v, img) = coloured(243, 243, water);
            let open = draw(9000.0, &v, 0, &img);
            let lake = |c: (usize, usize)| (21..39).contains(&c.0) && (21..39).contains(&c.1);
            for ((i, j, ch), &x) in open.indexed_iter() {
                if lake(cell_of(9000.0, PX, (N, N), i, j)) {
                    assert!(x < water[ch], "{water:?} at {i} {j}: {x}");
                }
            }
        }
        // frozen it is as white as any lake, whatever its colour: also just past the brightest a lake's photo is taken for
        for water in [PALE, TEAL, [99, 128, 113], [140; 3], [141; 3], [235, 236, 238]] {
            let (v, img) = coloured(243, 243, water);
            let white = mean(&draw(9000.0, &v, 8, &img), 9000.0, |c| (21..39).contains(&c.0) && (21..39).contains(&c.1));
            assert!(white > 200.0, "{water:?} frozen: {white}");
        }
        // where the cells are part land the photo decides: a pale field in them is no water
        let (v, img) = coloured(180, 180, PALE);
        assert!(mean(&draw(9000.0, &v, 0, &img), 9000.0, |c| (21..39).contains(&c.0) && (21..39).contains(&c.1)) > 200.0);
        // and cells nobody measured are no water by themselves (the open sea is as dark as its photo; Greenland is not)
        let (v, img) = (Array2::from_elem((N, N), 255), paint(9000.0, |_, _| SAND));
        assert!(mean(&draw(9000.0, &v, 0, &img), 9000.0, |_| true) > 220.0);
    }

    #[test]
    fn an_open_lake_is_one_at_any_height() {
        // near the sea's level, with its floor carved or not (Spec's grid differs by tile level and by --sea)
        for (share, water) in [(200, TEAL), (243, TEAL), (243, PALE)] {
            let (v, img) = coloured(share, share, water);
            let at = |h: f64| {
                let look = country(params(), 9000.0, v.clone(), (0, 0), Array2::from_elem((33, 33), h));
                let out = look.apply_core(img.view(), None).expect("snow");
                mean(&out, 9000.0, |c| (21..39).contains(&c.0) && (21..39).contains(&c.1))
            };
            let (low, high) = (at(2.0), at(6.0));
            assert!(low < 110.0 && (low - high).abs() < 1.0, "{share} {water:?}: {low} at 2 m, {high} at 6 m");
        }
    }

    #[test]
    fn a_full_cell_s_water_fades_out() {
        // no line where the cells' share says water and the photo does not: the whole change over some 50 m at least
        let size = 1500.0;
        let v = Array2::from_shape_fn((N, N), |(_, i)| if i < 29 { 243 } else { [200, 100, 0][(i - 29).min(2)] });
        let img = paint(size, |_, _| PALE);
        let open = draw(size, &v, 0, &img);
        let row: Vec<i32> = (0..PX).map(|j| open[(PX / 2, j, 0)] as i32).collect();
        let (low, high) = (*row.iter().min().unwrap(), *row.iter().max().unwrap());
        assert!(high - low > 90, "{low} {high}");
        let most = row.windows(9).map(|w| (w[8] - w[0]).abs()).max().unwrap();
        assert!(most * 100 < (high - low) * 98, "{most} of {} within 47 m", high - low);
        assert!(row.windows(2).all(|w| (w[1] - w[0]).abs() * 100 < (high - low) * 30), "{row:?}");
    }

    #[test]
    fn a_teal_river_and_a_road_over_the_lake_are_as_the_photo_has_them() {
        // moving water in cells that are part land: green banks are as green, so its own gate stays (G - R)
        let size = 6000.0;
        let v = Array2::from_shape_fn((N, N), |(j, _)| if j == 30 { 110 } else { 0 });
        let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [58, 86, 80] });
        let mut land = country(params(), size, v.clone(), (0, 0), Array2::from_elem((33, 33), 300.0));
        land.water = Some(Array2::from_elem((PX, PX), WATER_LAND));
        assert_eq!(draw(size, &v, 0, &img), land.apply_core(img.view(), None).expect("snow"));
        // a cleared road's bridge keeps its deck, a white one's is white: no water by the cell it crosses
        let (v, img) = coloured(243, 243, SAND);
        let mut look = country(params(), size, v, (0, 0), Array2::from_elem((33, 33), 300.0));
        look.field.as_mut().unwrap().road[0][2] = 1.0;
        look.road = Some(Array2::from_shape_fn((PX, PX), |(i, _)| if (120..136).contains(&i) { 3 } else { 0 }));
        let out = look.apply_core(img.view(), None).expect("snow");
        assert!(top(&out, 128, 128) > 225 && top(&out, 100, 128) < SAND[0] as i32, "{} {}", top(&out, 128, 128), top(&out, 100, 128));
    }

    #[test]
    fn an_open_lake_s_more_water() {
        let mut r = Random(4);
        let mut q = || r.next(1001) as f64 / 1000.0;
        for _ in 0..20000 {
            let (a, b, full, still, ice, wood) = (q(), q(), q(), q(), q(), q());
            let (water, lake) = (a.min(b), a.max(b));
            let more = open_more(water, lake, full, still, ice);
            for s in [still, still * wood, 0.0] {       // (water_split's still is at most the pack's)
                let (white, open) = water_split(water, lake * (1.0 - wood), s, ice);
                assert!(more >= 0.0 && white + open + more <= 1.0 + 1e-12);
            }
            assert_eq!(open_more(water, lake, full, 1.0, 1.0), 0.0, "a frozen lake as it was");
            assert_eq!(open_more(water, lake, 0.0, still, 1.0), 0.0, "under full ice only full cells that are no lake's");
            assert_eq!(open_more(water, water, 0.0, still, ice), 0.0, "the first rule's water as it was");
            assert_eq!(open_more(water, lake, 0.0, 0.0, 0.0), 0.0, "a river by the first rule");
            assert!((water + open_more(water, lake, full, 1.0, 0.0) - lake.max(full)).abs() < 1e-12);
        }
    }

    #[test]
    fn a_wood_is_told_by_its_place_and_its_colour() {
        // a point, its colour and the heights round it: nothing of the texture's, not its corner nor its size
        let islands = [(-100.0, 60.0, 260.0, 7.0), (1500.0, 40.0, 180.0, 5.0), (-1400.0, -1500.0, 500.0, 9.0)];
        let h = |x: f64, y: f64| 120.0 + island_height(&islands, x, y);
        let colour = |c: [u8; 3]| (c[0] as f64, c[1] as f64, c[2] as f64);
        let (whole, part) = (ground(6000.0, 45.0, h), {
            // (the same nodes, those round its own quarter alone)
            let all = ground(6000.0, 45.0, h);
            let (at, n) = (all.x0 + 60.0 * all.step, 50);
            Ground::new(&Array2::from_shape_fn((n, n), |(j, i)| h(at + i as f64 * 45.0, at + j as f64 * 45.0)), at, at, 45.0)
        });
        let (mut r, mut woods) = (Random(8), 0);
        for _ in 0..4000 {
            // (WOOD_LOW_M and a node in from the part's edges)
            let mut q = || part.x0 + 325.0 + r.next(155000) as f64 / 100.0;
            let (x, y) = (q(), q());
            let wood = whole.wood(x, y, colour(WOOD));
            assert!((wood - part.wood(x, y, colour(WOOD))).abs() < 1e-9, "{x} {y}");
            assert!(whole.wood(x, y, colour(WATER)) < 0.05, "blue: {x} {y}");
            woods += (wood > 0.9) as usize;
        }
        assert!(woods > 50, "{woods}");
        assert!(whole.wood(-100.0, 60.0, colour(WOOD)) == 1.0 && whole.wood(700.0, 700.0, colour(WOOD)) == 0.0);
        assert_eq!(ground(6000.0, 120.0, h).known, 0.0, "heights too far apart to tell");
    }

    #[test]
    fn a_wood_s_blocks_are_the_tile_s() {
        // round 6's review: a mean over the texels near by, cut by the texture's edge, was another in each of two textures. Of
        // two neighbours each has the same wood at every texel both show but the outer half of its gutter (8 texels; 4 in a
        // texture of 128 px), whatever the photo; a clearing of a few texels makes no hole in it and one of many does
        let h = |x: f64, y: f64| 120.0 + 10.0 * (x / 120.0).dsin() * (y / 95.0 + 1.5).dsin();
        let g = ground(4000.0, 45.0, h);
        let photo = |i: i64, j: i64| {
            let mut r = Random(((i / 5) * 7919 + (j / 3) * 104729 + (1 << 40)) as u64);
            if r.next(100) < 55 { WOOD } else { [120, 100, 80] }
        };
        for (t, k, gutter) in [(1.0, 8, 8), (2.0, 8, 8), (4.0, 8, 8), (8.5, 4, 8), (11.7, 1, 8), (17.0, 1, 8), (2.0, 4, 4), (8.5, 4, 4)] {
            let px = 64 + 2 * gutter;
            // (texel (0, 0) of a texture whose corner is world texel (north row, west column))
            let make = |row: i64, col: i64| -> Vec<u8> {
                (0..px * px).flat_map(|q| photo(row + q / px, col + q % px)).collect()
            };
            let side = |row: i64, col: i64| (col as f64 * t, -(row + px) as f64 * t, px as f64 * t);
            let (row, col) = (-32 - gutter, -48 - gutter);         // (tiles of 64 texels and their gutters)
            let new = |src, row, col| Woods::new(&g, src, px as usize, side(row, col), (col + gutter) as f64 * t);
            let (own, east, south) = (make(row, col), make(row, col + 64), make(row + 64, col));
            let (mut a, mut b, mut c) = (new(&own, row, col), new(&east, row, col + 64), new(&south, row + 64, col));
            assert_eq!((a.k, b.k, c.k), (k, k, k), "{t} {gutter}");
            assert_eq!((a.first, a.part), (gutter as usize % k, a.n), "from the tile's own corner on, blended all over: {t}");
            let mut seen = (0, 0);
            for u in gutter as usize / 2..3 * gutter as usize / 2 {
                for v in 0..px as usize {
                    let of = |i: i64, j: i64| { let p = photo(i, j); (p[0] as f64, p[1] as f64, p[2] as f64) };
                    let e = of(row + v as i64, col + 64 + u as i64);
                    let (x, y) = (a.at(v, 64 + u, e), b.at(v, u, e));
                    assert!((x - y).abs() < 1e-6, "east {t} {v} {u}: {x} {y}");
                    let e = of(row + 64 + u as i64, col + v as i64);
                    let (z, w) = (a.at(64 + u, v, e), c.at(u, v, e));
                    assert!((z - w).abs() < 1e-6, "south {t} {v} {u}: {z} {w}");
                    seen = (seen.0 + (x > 0.9) as usize, seen.1 + (x < 0.1) as usize);
                }
            }
            assert!(seen.0 > 20 && seen.1 > 20, "{t}: woods and clearings {seen:?}");
        }
        let holed = |n: usize| {
            let px = 128usize;
            let src: Vec<u8> = (0..px * px).flat_map(|q| {
                let (i, j) = (q / px, q % px);
                if i.abs_diff(64) < n && j.abs_diff(64) < n { [120, 100, 80] } else { WOOD }
            }).collect();
            Woods::new(&g, &src, px, (-128.0, -128.0, 256.0), -128.0).at(64, 64, (0.0, 0.0, 0.0))
        };
        assert_eq!((holed(3), holed(16)), (1.0, 0.0));
    }

    #[test]
    fn a_wood_stays_as_the_photo_moves() {
        // round 7's review: a terrain block's photo has no gutter and moves by 128 m (its corner half a square of the ground off
        // the grid). It ended in a cut block, and its last whole one was blended with none: a wood that was gone in the next
        // photo. At every texel two such photos show they have the same wood, to the last bit
        let g = ground(1400.0, 32.0, |x: f64, y: f64| 120.0 + 10.0 * (x / 120.0).dsin() * (y / 95.0 + 1.5).dsin());
        let side = 256.0;
        let mut r = Random(9);
        for (t, off) in [(0.25, 0.5), (0.5, 0.5), (1.0, 0.5), (1.0, 1.0), (2.0, 0.5), (2.0, 1.0)] {
            let px = (side / t) as usize;
            let paint = |i: i64, j: i64| {
                let mut r = Random(((i.div_euclid(5)) * 7919 + (j.div_euclid(3)) * 104729 + (1 << 40)) as u64);
                if r.next(100) < 55 { WOOD } else { [120, 100, 80] }
            };
            // (a photo about (cx, cy); its texels by their places in the world)
            let corner = |cx: f64, cy: f64| (cx - 0.5 * side - off, cy - 0.5 * side - off);
            let make = |cx: f64, cy: f64| -> Vec<u8> {
                let ((x0, y0), n) = (corner(cx, cy), px as i64);
                let (west, north) = (((x0 + off) / t) as i64, ((y0 + off + side) / t) as i64);
                (0..n * n).flat_map(|q| paint(-north + q / n, west + q % n)).collect()
            };
            let one = make(0.0, 0.0);
            let (x0, y0) = corner(0.0, 0.0);
            let mut a = Woods::new(&g, &one, px, (x0, y0, side), x0);
            assert_eq!((a.k, a.first, a.n, a.part), (8, 0, px / 8, (16.0 / t) as usize), "{t}");
            for (cx, cy) in [(128.0, 0.0), (0.0, -128.0), (-128.0, 128.0)] {
                let two = make(cx, cy);
                let (x1, y1) = corner(cx, cy);
                let mut b = Woods::new(&g, &two, px, (x1, y1, side), x1);
                let (di, dj) = ((-cy / t) as i64, (cx / t) as i64);       // (its first texel, in the other's)
                let mut seen = [0; 3];
                for q in 0..6000 {
                    // (a texel of both, every other one within 12 of an end of theirs)
                    let mut place = |d: i64| {
                        let (lo, hi) = (d.max(0), px as i64 + d.min(0) - 1);
                        match q % 4 { 0 => hi - r.next(12), 1 => lo + r.next(12), _ => r.within(lo, hi) }
                    };
                    let (i, j) = (place(di), place(dj));
                    let (x, y) = (a.at(i as usize, j as usize, (0.0, 0.0, 0.0)), b.at((i - di) as usize, (j - dj) as usize, (0.0, 0.0, 0.0)));
                    assert_eq!(x, y, "{t} m a texel, to {cx} {cy}: {i} {j}");
                    seen[if x < 0.1 { 0 } else if x > 0.9 { 1 } else { 2 }] += 1;
                }
                assert!(seen.iter().all(|&n| n > 200), "{t}: {seen:?}");
            }
        }
    }

    fn grids(v: &Array2<u8>) -> WaterShare {
        WaterShare::new(PackGrid { v: v.clone(), north: 0.0, west: 0.0, res: PACK_RES, scale: 250.0, nodata: Some(255) })
    }

    #[test]
    fn a_narrow_lake_is_drawn_evenly() {
        // 24 cells long and about two wide, slanting: by its 3 x 3 cells it is still water in one and none in the next
        let mut r = Random(4);
        for turned in [false, true] {
            let mut v = Array2::<u8>::zeros((N, N));
            for k in 0..24usize {
                let (j, i) = (24 + k / 3, 18 + k);
                let main = 200 + r.within(0, 45) as u8;
                for (q, x) in [(j, main), (j + 1, if k % 3 == 2 { 170 } else { 60 }), (j - 1, if k % 3 == 0 { 130 } else { 10 })] {
                    v[if turned { (i, q) } else { (q, i) }] = x;
                }
            }
            let body = grids(&v).body;
            for (q, &x) in v.indexed_iter() {
                assert!((x as f64) < 0.5 * 250.0 || body[q] as f64 >= PACK_LAKE.1 * 250.0, "{q:?}, {x}: {}", body[q]);
            }
            let size = 12000.0;
            let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [36, 42, 52] });
            let (open, frozen) = (draw(size, &v, 0, &img), draw(size, &v, 8, &img));
            let share = shares_of(size, &v);
            let lake: Vec<i32> = share.indexed_iter().filter(|&(_, &s)| s >= 0.6).map(|(q, _)| top(&frozen, q.0, q.1)).collect();
            let snow = mean(&frozen, size, |c| v[c] == 0) as i32;
            let dark = lake.iter().filter(|&&x| x < snow - 40).count();
            assert!(lake.len() > 1000 && dark == 0, "{dark} of {} lake texels are dark ({snow})", lake.len());
            assert!(mean(&open, size, |c| v[c] >= 200) < 100.0);
        }
    }

    #[test]
    fn a_wide_lake_s_ice_ends_in_no_straight_cut() {
        // a wide lake with a long arm two cells wide, the wide lakes frozen and the small ones open (Quabbin's east arm)
        let v = Array2::from_shape_fn((N, N), |(j, i)| match (j, i) {
            (24..=35, 14..=23) => 245,
            (29..=30, 24..=50) => 240,
            _ => 0,
        });
        let lake = grids(&v).lake;
        let wide = |x: u8| ((x as f64 / 250.0 - WIDE_LAKE.0) / (WIDE_LAKE.1 - WIDE_LAKE.0)).clamp(0.0, 1.0);
        for i in 15..50 {
            let (a, b) = (wide(lake[(29, i)]), wide(lake[(29, i + 1)]));
            assert!((a - b).abs() <= 0.16, "column {i}: {a:.2} to {b:.2}");
        }
        assert!(wide(lake[(29, 24)]) == 1.0 && wide(lake[(29, 48)]) < 0.05, "{:?}", lake.row(29));
        // ... and in the picture along the arm
        let size = 12000.0;
        let img = paint(size, |c, _| if v[c] == 0 { FIELD } else { [36, 42, 52] });
        let part = country(params(), size, v.clone(), (0, 8), Array2::from_elem((33, 33), 300.0));
        let part = part.apply_core(img.view(), None).expect("snow");
        let i = (0..PX).find(|&i| cell_of(size, PX, (N, N), i, 0).0 == 30).unwrap();
        let line: Vec<i32> = (0..PX).filter(|&j| (16..=48).contains(&cell_of(size, PX, (N, N), i, j).1)).map(|j| top(&part, i, j)).collect();
        // (over 190 m of 445 m a cell: a quarter of what is between ice and open water)
        let step = line.windows(5).map(|w| (w[4] - w[0]).abs()).max().unwrap();
        assert!(step * 4 <= line[0] - line[line.len() - 1] && line[0] > 200 && line[line.len() - 1] < 90, "{step}: {line:?}");
    }

    #[test]
    fn a_long_river_stays_open() {
        // two cells across, 0.4 to 0.9 water, over the whole window; and one that starts and ends in it, 70 cells long: past
        // the box of a whole lake. Neither has more still water than its 3 x 3 cells say, by more than a twentieth
        let n = 90;
        for (from, to) in [(0usize, 90usize), (10, 80)] {
            let mut r = Random(9);
            let mut v = Array2::<u8>::zeros((n, n));
            for i in from..to {
                let j = 30 + i / 4;
                v[(j, i)] = r.within(110, 200) as u8;
                v[(j + 1, i)] = r.within(40, 130) as u8;
            }
            let (g, by3) = (grids(&v), mean3(&v));
            let still = |x: u8| ((x as f64 / 250.0 - PACK_LAKE.0) / (PACK_LAKE.1 - PACK_LAKE.0)).clamp(0.0, 1.0);
            let of = |a: &Array2<u8>| v.indexed_iter().filter(|&(_, &x)| x >= 50).map(|(q, _)| still(a[q])).sum::<f64>()
                / v.iter().filter(|&&x| x >= 50).count() as f64;
            assert!(of(&g.body) <= of(&by3) + 0.05 && of(&g.body) < 0.6, "{from}..{to}: {:.2}, by 3 x 3 {:.2}", of(&g.body), of(&by3));
            assert!(g.lake.iter().all(|&x| x as f64 <= WIDE_LAKE.0 * 250.0), "no wide lake's ice on it");
        }
    }

    #[test]
    fn a_lake_is_the_same_from_every_window() {
        // (snowcover.WATER_PAD: cells of the pack read past a texture's; the last of them is the blend's, so a cell has all
        // it is told from in one less)
        const PAD: usize = REACH;
        let n = 2 * PAD + 90;
        let mut r = Random(21);
        let mut short = 0;
        for _ in 0..12 {
            let mut v = shares(&mut r, n);
            for _ in 0..12 {        // (narrow lakes and rivers all over it)
                let (mut j, mut i) = (r.next(n as u64), r.next(n as u64));
                for _ in 0..r.within(3, 90) {
                    if (0..n as i64).contains(&j) && (0..n as i64).contains(&i) {
                        v[(j as usize, i as usize)] = r.within(90, 250) as u8;
                    }
                    (j, i) = (j + r.within(-1, 1), i + r.within(0, 1));
                }
            }
            let whole = grids(&v);
            for _ in 0..4 {
                let (j0, i0) = (r.next(60) as usize, r.next(60) as usize);
                let differ = |pad: usize| {
                    let a = (PAD + j0, PAD + i0);
                    let part = grids(&Array2::from_shape_fn((30 + 2 * pad, 30 + 2 * pad), |(j, i)| v[(a.0 - pad + j, a.1 - pad + i)]));
                    (0..30 * 30).filter(|q| {
                        let (j, i) = (q / 30, q % 30);
                        let (p, w) = ((pad + j, pad + i), (a.0 + j, a.1 + i));
                        part.lake[p] != whole.lake[w] || part.body[p] != whole.body[w]
                    }).count()
                };
                assert_eq!((differ(PAD), differ(PAD - 1)), (0, 0));
                short += differ(17);
            }
        }
        assert!(short > 0, "the pad is wide enough for nothing");
    }

    #[test]
    fn the_reach_is_the_padding() {
        // a whole lake of 64 cells, and a point a hair past the middle of the dry cell before it: the blend asks that cell and
        // the shore's, whose lake ends 65 cells on; the lake read to there is whole, a cell less and it is a river
        let v = Array2::from_shape_fn((200, 300), |(j, i)| if j == 100 && (100..164).contains(&i) { 250 } else { 0 });
        let at = |pad: usize| {
            // (cells within `pad` of the point's own, column 98)
            let g = WaterShare::new(PackGrid { v: v.slice(s![100 - pad..=100 + pad, 98 - pad..=98 + pad]).to_owned(), north: 0.0,
                                               west: 0.0, res: PACK_RES, scale: 250.0, nodata: Some(255) });
            g.body_at(-(pad as f64 + 0.5) * PACK_RES, (pad as f64 + 0.75) * PACK_RES).unwrap()
        };
        assert!((at(REACH) - 0.25).abs() < 1e-9 && at(REACH - 1) < 0.1, "{} {}", at(REACH), at(REACH - 1));
        assert_eq!(at(REACH), at(REACH + 20));
    }

    /// How still the water is at a point of a grid (rows, columns, whole numbers in the cells' middles), as pack_water has it.
    fn still_at(g: &WaterShare, j: f64, i: f64) -> f64 {
        let (lat, lon) = (g.grid.north - (j + 0.5) * g.grid.res, g.grid.west + (i + 0.5) * g.grid.res);
        smooth(g.body_at(lat, lon).unwrap(), PACK_LAKE.0, PACK_LAKE.1)
            * smooth(g.grid.at(lat, lon).unwrap().0, LAKE_SOME.0, LAKE_SOME.1)
    }

    #[test]
    fn a_river_beside_a_lake_keeps_its_mean() {
        // round 6's review: a river in column 90, one dry column, a lake beside it: the river's own 3 x 3 mean, 50. And its
        // texels as far as the cell goes: the bank between them hands no ice of the lake over (round 7's refuting look, 1)
        let v = Array2::from_shape_fn((181, 181), |(j, i)| match (j, i) { (_, 90) => 150, (70..=109, 92 | 93) => 245, _ => 0 });
        let g = grids(&v);
        assert_eq!((g.body[(90, 90)], g.body[(90, 92)], g.body[(90, 94)]), (50, 245, 245));
        for (off, most) in [(0.0, 0.0), (0.2, 0.0), (0.3, 0.0), (0.4, 0.1), (0.5, 0.3)] {
            let still = still_at(&g, 90.0, 90.0 + off);
            assert!(still <= most, "{off} cells from the river's middle: {still:.2}");
        }
        assert!((0..=5).all(|k| still_at(&g, 90.0, 92.0 + 0.3 * k as f64) == 1.0), "the lake to its shores");
    }

    #[test]
    fn a_lake_s_own_scraps_are_no_river() {
        // round 7's pictures: a sound between the wooded islands of a frozen lake, one of its cells too poor in water to be the
        // lake's. The dry cell beside it, where it joins the lake, has the lake's ice: no black pool with a straight edge there
        let v = Array2::from_shape_fn((181, 181), |(j, i)| match (j, i) {
            (..=88, _) | (92.., _) | (91, ..=90) => 245,
            (90, 91) | (90, 100..) => 20,       // (that cell, less than a bay has: BAY_LEVELS; and a brook)
            _ => 0,
        });
        let (g, own) = (grids(&v), mean3(&v));
        assert_eq!((g.body[(90, 90)], held_of(&v, 250.0)[(90, 91)]), (245, 0), "the sound");
        // the brook, a dry row on from the lake: the row between is its bank
        assert!((102..178).all(|i| g.body[(91, i)] == own[(91, i)] && g.body[(89, i)] == own[(89, i)]), "{:?}", g.body.row(91));
        // ... whatever the water there: a dry cell takes a body's ice only if all the water round it joins to that beside it
        let mut r = Random(77);
        let (mut banks, mut shores) = (0, 0);
        for _ in 0..40 {
            let v = shares(&mut r, 60);
            let (wet, scale) = (least(POND_LEVELS[0].0, 250.0), 250.0);
            let full = v.mapv(|x| if x == 255 { 250 } else { x });
            let held = held_of(&full, scale);
            let shore = WaterShare::shore(&held, &full, scale);
            for (q, &x) in full.indexed_iter().filter(|&(_, &x)| x < wet) {
                let round: Vec<_> = around(q, full.dim()).filter(|&c| full[c] >= wet).collect();
                let mut mine: Vec<_> = round.iter().copied().filter(|&c| held[c] > 0).collect();
                let mut k = 0;
                while k < mine.len() {
                    let c = mine[k];
                    round.iter().filter(|p| p.0.abs_diff(c.0) <= 1 && p.1.abs_diff(c.1) <= 1).for_each(|p| if !mine.contains(p) { mine.push(*p) });
                    k += 1;
                }
                let top = around(q, full.dim()).map(|c| held[c]).max().unwrap();
                assert_eq!(shore[q], if mine.len() == round.len() { top } else { 0 }, "{q:?} {x}");
                banks += (top > 0 && mine.len() < round.len()) as usize;
                shores += (top > 0 && round.iter().any(|&c| held[c] == 0) && mine.len() == round.len()) as usize;
            }
        }
        assert!(banks > 20 && shores > 100, "{banks} {shores}");
    }

    /// The bodies' shares on their own cells, as WaterShare::new has them for shore.
    fn held_of(v: &Array2<u8>, scale: f64) -> Array2<u8> {
        most(WaterShare::bays(v, WaterShare::arms(v, &mean3(v), scale), scale), &WaterShare::enclosed(v, scale))
    }

    #[test]
    fn wide_ice_stops_at_a_bank() {
        // round 6's review: the sea to column 88, a dry bank, a lake of two columns: not the sea's ice on it
        let v = Array2::from_shape_fn((181, 181), |(j, i)| match (j, i) { (_, ..=88) => 255, (70..=109, 90 | 91) => 180, _ => 0 });
        let g = grids(&v);
        assert_eq!((g.lake[(90, 88)], g.lake[(90, 89)], g.lake[(90, 90)]), (230, 230, 120));
    }

    #[test]
    fn a_dry_wall_parts_the_water() {
        // one dry column: no water left of it changes with what lies right of it, and beside a river it takes no lake's ice
        let mut r = Random(51);
        let n = 80;
        for round in 0..60 {
            let (left, right) = (shares(&mut r, n), shares(&mut r, n));
            let river: Vec<u8> = (0..n).map(|_| r.within(90, 160) as u8).collect();
            let c = 40;
            let of = |right: &dyn Fn((usize, usize)) -> u8| Array2::from_shape_fn((n, n), |q| match q.1 {
                i if i == c => 0,
                i if i > c => right(q),
                i if round % 2 == 1 => if i == c - 1 { river[q.0] } else { 0 },
                _ => left[q],
            });
            let v = of(&|q| right[q]);
            let (a, b) = (grids(&v), grids(&of(&|_| 0)));
            for (q, &x) in a.body.indexed_iter().filter(|(q, _)| q.1 < c) {
                assert_eq!((x, a.lake[q]), (b.body[q], b.lake[q]), "round {round}, {q:?}");
            }
            if round % 2 == 1 {
                let own = mean3(&v);
                assert!((0..n).all(|j| a.body[(j, c)] == own[(j, c)]), "round {round}: the wall beside the river");
            }
        }
    }

    #[test]
    fn one_rule_at_every_level() {
        // a wide texture's cells stand for 2 x 2 or more of the pack's: they are read by the same rule
        let mut r = Random(52);
        for _ in 0..10 {
            let v = shares(&mut r, 90);
            let at = |res: f64| WaterShare::new(PackGrid { v: v.clone(), north: 0.0, west: 0.0, res, scale: 250.0, nodata: Some(255) });
            let one = at(PACK_RES);
            for k in [2.0, 4.0, 16.0] {
                let g = at(k * PACK_RES);
                assert!(g.lake == one.lake && g.body == one.body, "cells of {k}");
            }
        }
    }

    #[test]
    fn the_box_of_a_whole_lake() {
        // WHOLE_CELLS: a lake a cell wide is whole at 64 cells, a river at 65; its 3 x 3 mean is a third of it
        for (long, body) in [(WHOLE_CELLS, 250), (WHOLE_CELLS + 1, 83)] {
            let v = Array2::from_shape_fn((9, 90), |(j, i)| if j == 4 && (10..10 + long).contains(&i) { 250 } else { 0 });
            assert_eq!((grids(&v).body[(4, 40)], WHOLE_CELLS), (body, 64), "{long}");
        }
        // WHOLE_LEVELS: with a brook of 0.08 water it ends at the second level of POND_LEVELS, of 0.2 at the third: too late
        for (brook, body) in [(20, 250), (50, 83)] {
            let v = Array2::from_shape_fn((9, 90), |(j, i)| match (j, i) { (4, 10..=39) => 250, (4, 40..) => brook, _ => 0 });
            assert_eq!(grids(&v).body[(4, 20)], body, "a brook of {brook}");
        }
        // WHOLE_FULL: of ten cells five of half and two of 0.8 water are enough, four or one are not
        for (half, full, whole) in [(5, 2, true), (4, 2, false), (5, 1, false)] {
            let v = Array2::from_shape_fn((9, 90), |(j, i)| match (j, i) {
                (4, 10..=19) => if i < 10 + full { 210 } else if i < 10 + half { 130 } else { 60 },
                _ => 0,
            });
            assert_eq!(grids(&v).body[(4, 18)] == 210, whole, "{half} {full}");
        }
    }

    #[test]
    fn the_box_of_a_bay() {
        // a wide lake to the grid's edge, a sound of 0.4 water off it, a cell wide: no arm (ARM_SHARE), a river's share by its
        // 3 x 3 cells. Of 16 cells it is the lake's to its end (round 7's pictures: such sounds between the islands of frozen
        // lakes stood black in the ice), of 17 it goes on as a river does
        for (long, body) in [(8, 245), (16, 245), (17, 33)] {
            let v = Array2::from_shape_fn((181, 181), |(j, i)| if i <= 40 { 245 } else if j == 90 && i <= 40 + long { 100 } else { 0 });
            assert_eq!(grids(&v).body[(90, 39 + long)], body, "{long}");
        }
    }

    #[test]
    fn the_mean_along_a_river() {
        // ALONG_CELLS: a river a cell wide (its 3 x 3 cells: 50) into a reach of three (from column 40 on): the first cell
        // whose mean is more has it three cells on, not four
        let v = Array2::from_shape_fn((30, 90), |(j, i)| match (j, i) { (15, ..=39) => 150, (14..=16, 40..) => 180, _ => 0 });
        let body = grids(&v).body;
        assert_eq!((body[(15, 35)], body[(15, 36)], body[(15, 37)]), (50, 56, 75), "{:?}", body.row(15));
        // ... joined to it inside its box of 7 x 7: a second river two columns off is no part of it, but where they meet
        let v = Array2::from_shape_fn((60, 60), |(j, i)| match (j, i) {
            (_, 20) => 150,
            (..=40, 22) | (40, 21) => 250,
            _ => 0,
        });
        let (body, own) = (grids(&v).body, mean3(&v));
        assert_eq!((body[(20, 20)], own[(20, 20)]), (50, 50));
        assert!(body[(20, 22)] == own[(20, 22)] && body[(40, 20)] > 60, "{} {}", body[(20, 22)], body[(40, 20)]);
    }

    #[test]
    fn heights_say_nothing_where_none_are_read() {
        // a texture whose pack has no lake that these tables freeze (lakes_in, as snowcover.spec_for_box puts it together): the
        // heights are nothing to the look, so it never reads them
        let size = 6000.0;
        let half = 0.5 * size / 111320.0;
        let box_ = (AT.0 - half, AT.1 - half / AT.0.to_radians().dcos(), AT.0 + half, AT.1 + half / AT.0.to_radians().dcos());
        let mut r = Random(31);
        let mut no = 0;
        for _ in 0..120 {
            let v = shares(&mut r, 90);
            let img = photo(&mut r, size, 96, &v).mapv(|x| x.min(60));
            let ice = (8 * r.within(0, 1) as i32, 8 * r.within(0, 1) as i32);
            let mut look = country(params(), size, v, ice, Array2::from_elem((33, 33), 120.0));
            let (.., narrow, broad) = lakes_in(look.wsh.as_ref(), box_, 0.12);
            if (narrow && ice.0 > 0) || (broad && ice.1 > 0) {
                continue;
            }
            let bare = look.apply_core(img.view(), None);
            look.ground = Some(ground(size, 45.0, |x, y| 120.0 + 0.02 * (x + y).abs()));
            assert_eq!(look.apply_core(img.view(), None), bare);
            no += (ice != (0, 0)) as usize;
        }
        assert!(no > 5, "{no}");
    }

    #[test]
    fn selftest_is_the_same_everywhere() {
        // (the lakes without woods in them as they were before those were told from the ice)
        assert_eq!(selftest(1, 8, 96, params()), LAKES);
        let h = both(1, 8, 96, params());
        assert_eq!(h, both(1, 8, 96, params()));
        assert_ne!(h, both(2, 8, 96, params()));
        assert_ne!(islands(1, 8, 96, params()), islands(2, 8, 96, params()));
        assert_eq!(h, GOLDEN, "the lakes' drawing changed (or this platform draws it differently)");
    }

    const LAKES: u64 = 16349108563132324595;
    /// snowlook_selftest(1, 8, 96), the same number on Linux and Windows (test_snowcover.py LOOK_SELFTEST is the same one).
    const GOLDEN: u64 = 2435466772393123087;
}
