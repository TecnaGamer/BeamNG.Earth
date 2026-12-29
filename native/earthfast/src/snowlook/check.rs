//! A country of lakes drawn whole, from made-up photos and water shares: snowlook_selftest (the same bytes on Linux and
//! Windows) and the tests of the lakes' one water rule (pack_water, water_split).

use super::*;

/// snowcover.PARAMS (test_snowcover.py: the selftest's hash with either is one).
#[rustfmt::skip]
const PARAMS: [f64; N_PARAMS] = [
    300.0, 0.7, 1.19, 150.0, 250.0, 3.0, 20.0, 0.4, 0.15, 1.4, 0.2, 0.2, 0.34, 0.92, 0.97, 1.0, 0.12, 0.8, 0.45, 1.04,
    236.0, 240.0, 246.0, 222.0, 225.0, 230.0, 204.0, 207.0, 212.0, 186.0, 183.0, 178.0, 0.0, 0.6, 0.85, 1.0, 1.0, 1.0, 1.0,
    4.0, 256.0, 6.0, 1.0, 0.7, 0.98, -0.012, 0.012, 250.0, -0.06, 0.0, 0.7, 0.85, 0.22, 0.38, 0.02, 0.06, 0.08, 0.2, 0.65,
    300.0, 0.55, 0.05, 0.11, 1.5, 4.0, 0.3, 0.75, 1.1, 0.35, 0.55, 400.0, 2.0, 6.0, 0.0001, 0.0004, 0.4, 0.55, 0.05, 0.1,
    700.0, 1400.0, 0.85, 138.0, 106.0, 76.0, 0.9, 0.3, 0.55,
];
const AT: (f64, f64) = (45.0, 10.0);

/// The look of a square of `size` m about AT: snow everywhere, the lakes' ice (small, wide) in eighths, the water shares v
/// (0..250, 255 no data; AT at the middle of the grid), heights u (geodetic m, a square grid over the square).
fn country(p: SnowParams, size: f64, v: Array2<u8>, ice: (i32, i32), u: Array2<f64>) -> SnowLook {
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
    }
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

/// selftest for test_snowcover.py and Wine; params: snowcover.PARAMS (None: the copy here).
#[pyfunction]
#[pyo3(signature = (seed, scenes, px, params=None))]
pub fn snowlook_selftest(seed: u64, scenes: usize, px: usize, params: Option<Vec<f64>>) -> PyResult<u64> {
    let p = SnowParams::from_slice(params.as_deref().unwrap_or(&PARAMS))?;
    Ok(selftest(seed, scenes, px.clamp(2, 1024), p))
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
        for (cells, bay) in [(6usize, true), (7, true), (9, false)] {
            let g = of(&|j, i| match (j, i) { (20..=30, 10..=20) => 240, (25, i) if i > 20 && i <= 20 + cells => 100, _ => 0 });
            assert_eq!(g.body[(25, 20 + cells)] == 240, bay, "{cells}");
            assert_eq!(g.lake[(25, 20 + cells)] == 240, bay, "{cells}: by the wide lakes' ice");
        }
        // beside a pond it is no bay
        let g = of(&|j, i| match (j, i) { (25, 20 | 21) => 240, (25, 22..=32) => 100, _ => 0 });
        assert!((24..=32).all(|i| g.body[(25, i)] < 75), "{:?}", g.body.row(25));
    }

    #[test]
    fn selftest_is_the_same_everywhere() {
        let h = selftest(1, 8, 96, params());
        assert_eq!(h, selftest(1, 8, 96, params()));
        assert_ne!(h, selftest(2, 8, 96, params()));
        assert_eq!(h, GOLDEN, "the lakes' drawing changed (or this platform draws it differently)");
    }

    /// selftest(1, 8, 96), the same number on Linux and Windows (test_snowcover.py LOOK_SELFTEST is the same one).
    const GOLDEN: u64 = 7910895183259493197;
}
