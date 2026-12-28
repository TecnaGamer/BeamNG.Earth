//! Lake ice by height (local weather S1; ~/bnge-tests/weather-1228-docs/LAKE-ICE-PLAN.md section 3): for one forcing cell,
//! the share 0..8 of its small and of its wide lakes frozen and white at every band row of its snow table
//! (snowfield.rs), from the cell's own hours and the satellites' map. The photos draw it (snowlook.rs: the two last
//! columns of an S1 table). By height, as an alpine lake freezes weeks before the valley's (the idea is OmdevShastri's,
//! PR #1715; no code of it is here).
//!
//!   - thickness by freezing degree-days, snow.rs lake_ice's formula, but from the LOWEST sum of the last 24 hours: ice
//!     that a mild afternoon takes away again is never drawn (at 0 degC, +-6, the hourly sum changed the share twice a
//!     day, and every change makes photos again);
//!   - the share by snow::lake_share, its 15 % hysteresis from the share last published;
//!   - a wide lake needs WIDE_FDD times the degree-days (its size and, unknown to us, its depth), and where the IMS maps
//!     saw it on both of the newest two days, open water or ice, they beat the model.
//!
//! The rule (the user, 2026-11-27) holds: never from the season, the calendar or the climate.
//!
//! Integers only (as snow.rs): the same records and counts give the same shares on every platform. A module of its own:
//! snow.rs, snowfield.rs and snowobs.rs are hashed into the snow pack's kernel_sha256 (bin/snowpack_build.rs), and an edit
//! there starts every carry of the pack cold.

use crate::snow::{downscale, isqrt, lake_share, Site, F_T2M, MISSING};
use crate::snowfield::band_site;
use crate::snowobs::BAND_M;

/// Hours the ice has to have lasted to be drawn: the lowest degree-day sum of this many counts; fewer known hours: none.
pub const HOLD_H: usize = 24;
/// The degree-days a wide lake needs for the ice of a small one [guess: the winter plan's 2.9 for lakes over 50 km2].
pub const WIDE_FDD: i64 = 3;
/// The settled depth bin (15 cm and up) from which the snow on the ice slows its growth (x 0.7, as snow::lake_ice). The
/// bin, not the depth: it settles over two evaluations, so the factor does not flap.
pub const SNOW_BIN: i64 = 4;
/// The IMS classes of water and of sea or lake ice (snowobs.rs).
pub const IMS_WATER: u8 = 1;
pub const IMS_ICE: u8 = 3;
/// A pixel on ground lower than this (m) is the sea's, which stays open and says nothing about lakes (snowcover.PARAMS
/// sea_h: from there water is a lake in the photos).
pub const SEA_Z: i32 = 6;
/// A day's map speaks for a cell's wide lakes with this many water and ice pixels (km2) [guess] ...
pub const OBS_MIN_PIX: i64 = 4;
/// ... open at most at this share of ice (permille), frozen at least at that one [guess]; between them the model stands.
pub const OPEN_MAX: i64 = 400;
pub const FROZEN_MIN: i64 = 600;
/// The least share of a wide lake seen frozen.
pub const SEEN_ICE: i64 = 6;

/// A band row's shares 0..8 of its (small, wide) lakes frozen: (row k, [small, wide]).
pub type IceRow = (i32, [i64; 2]);

/// The freezing degree-hours (0.01 degC h) at a site that held through the last HOLD_H hours up to `upto`: cold hours
/// add, warm ones take away, never below 0. An hour without a temperature changes nothing and is not a known one.
pub fn held_fdd(recs: &[&[i32]], upto: usize, s: &Site) -> i64 {
    let (mut fdd, mut known) = (0i64, 0usize);
    let mut last = [0i64; HOLD_H];
    for (i, r) in recs.iter().enumerate().take(upto.saturating_add(1)) {
        if r[F_T2M] != MISSING {
            fdd = (fdd - downscale(r, s).t).max(0);
            known += 1;
        }
        last[i % HOLD_H] = fdd;
    }
    if known < HOLD_H {
        return 0;
    }
    last.iter().copied().min().unwrap_or(0)
}

/// Ice thickness (mm) from degree-hours (0.01 degC h): 2.7 sqrt(degree-days) cm, x 0.7 under snow (snow::lake_ice).
pub fn ice_mm(fdd: i64, under_snow: bool) -> i64 {
    let ice = 27 * isqrt(fdd / 24) / 10;
    if under_snow {
        ice * 7 / 10
    } else {
        ice
    }
}

/// What the maps saw of a cell's wide lakes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Seen {
    Open,
    Frozen,
}

/// The (water, ice) pixels of one day's map among a cell's: each pixel's IMS class and its mean ground height (m).
pub fn ims_pixels(pixels: impl Iterator<Item = (u8, i32)>) -> (u32, u32) {
    let (mut water, mut ice) = (0u32, 0u32);
    for (v, z) in pixels {
        if z >= SEA_Z {
            water += (v == IMS_WATER) as u32;
            ice += (v == IMS_ICE) as u32;
        }
    }
    (water, ice)
}

/// The newest two days' (water, ice) pixels (newest first) as one answer: only when both days have OBS_MIN_PIX pixels
/// and agree; else None, the model's.
pub fn seen(days: &[(u32, u32)]) -> Option<Seen> {
    let day = |i: usize| -> Option<Seen> {
        let &(water, ice) = days.get(i)?;
        let (n, ice) = (water as i64 + ice as i64, ice as i64 * 1000);
        if n < OBS_MIN_PIX {
            None
        } else if ice <= OPEN_MAX * n {
            Some(Seen::Open)
        } else if ice >= FROZEN_MIN * n {
            Some(Seen::Frozen)
        } else {
            None
        }
    };
    let today = day(0)?;
    (day(1)? == today).then_some(today)
}

/// The shares of the rows k_lo.. (one per settled depth bin of flat ground in `bins`) of a cell at z_cell m, latitude
/// x 100, for the records up to `upto` (snow.rs layout); seen: the maps' word on its wide lakes; prev: the rows last
/// published (the hysteresis), a row not among them has none.
#[allow(clippy::too_many_arguments)]
pub fn lake_rows(recs: &[&[i32]], upto: usize, z_cell: i32, lat_e2: i32, k_lo: i32, bins: &[i64], seen: Option<Seen>,
                 prev: &[IceRow]) -> Vec<IceRow> {
    bins.iter().enumerate().map(|(i, &bin)| {
        let k = k_lo + i as i32;
        let old = prev.iter().find(|p| p.0 == k).map_or([-1i64; 2], |p| p.1);
        let fdd = held_fdd(recs, upto, &band_site(k * BAND_M, z_cell, lat_e2));
        let snowy = bin >= SNOW_BIN;
        let small = lake_share(ice_mm(fdd, snowy), old[0]);
        let wide = lake_share(ice_mm(fdd / WIDE_FDD, snowy), old[1]);
        let wide = match seen {
            Some(Seen::Open) => 0,
            Some(Seen::Frozen) => wide.max(SEEN_ICE),
            None => wide,
        };
        (k, [small, wide])
    }).collect()
}

/// A hash of many cells' rows from random forcing, bins, maps and previous shares (the Linux / Windows determinism
/// check, as snowfield.rs selftest).
pub fn selftest(seed: u64, cells: usize) -> u64 {
    let mut h = crate::snow::Fnv::new();
    let mut x = seed;
    let mut next = |m: u64| -> i64 {
        x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = x;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        ((z ^ (z >> 31)) % m.max(1)) as i64
    };
    for c in 0..cells {
        let mut f = crate::snow::random_records(seed.wrapping_add(c as u64), 246);
        // (colder or milder as a whole, a few hours without a temperature)
        let off = (next(2400) - 1200) as i32;
        for r in f.chunks_exact_mut(crate::snow::NF) {
            r[F_T2M] = if next(40) == 0 { MISSING } else { r[F_T2M] + off };
        }
        let recs = crate::snow::rows(&f);
        let (z_cell, lat_e2) = (next(3000) as i32, (next(15000) - 7500) as i32);
        let k_lo = z_cell / BAND_M - next(6) as i32;
        let bins: Vec<i64> = (0..1 + next(24)).map(|_| next(7)).collect();
        let days: Vec<(u32, u32)> = (0..next(3)).map(|_| (next(12) as u32, next(12) as u32)).collect();
        let mut prev: Vec<IceRow> = Vec::new();
        for upto in [23, 120, 239] {
            prev = lake_rows(&recs, upto, z_cell, lat_e2, k_lo, &bins, seen(&days), &prev);
            for (k, s) in &prev {
                h.add(*k as i64);
                h.add(s[0]);
                h.add(s[1]);
            }
        }
    }
    h.0
}

#[cfg(not(snow_standalone))]
pub mod py {
    //! The server's calls (server/snowfield.py).
    use super::*;
    use crate::snow::NF;
    use crate::snowfield::ROW_COLS;
    use numpy::{PyReadonlyArray1, PyReadonlyArray2};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;

    /// A cell's lake ice: forcing [n x NF] int32 (snow.rs layout), the current row, the cell (model ground m, latitude
    /// x 100), its snow table (k_lo and the rows of snowfield_table), the newest days' snowice_ims, newest first, and
    /// the rows last published (this function's, or none). Returns [(row k, small lakes' share 0..8, wide lakes')].
    #[pyfunction]
    #[pyo3(signature = (forcing, upto, z_cell, lat_e2, k_lo, table, ims=Vec::new(), prev=Vec::new()))]
    #[allow(clippy::too_many_arguments)]
    pub fn snowice_rows(forcing: PyReadonlyArray2<'_, i32>, upto: usize, z_cell: i32, lat_e2: i32, k_lo: i32,
                        table: Vec<Vec<i64>>, ims: Vec<(u32, u32)>, prev: Vec<(i32, i64, i64)>)
                        -> PyResult<Vec<(i32, i64, i64)>> {
        let a = forcing.as_array();
        if a.ncols() != NF {
            return Err(PyValueError::new_err(format!("snowice_rows: forcing needs {NF} columns, has {}", a.ncols())));
        }
        if table.iter().any(|r| r.len() != ROW_COLS) {
            return Err(PyValueError::new_err(format!("snowice_rows: the table's rows need {ROW_COLS} columns")));
        }
        let f: Vec<i32> = a.iter().copied().collect();
        // (a lake is flat: between the slopes facing the pole and the equator)
        let bins: Vec<i64> = table.iter().map(|r| (r[2] + r[4]) / 2).collect();
        let prev: Vec<IceRow> = prev.iter().map(|&(k, s, w)| (k, [s, w])).collect();
        Ok(lake_rows(&crate::snow::rows(&f), upto, z_cell, lat_e2, k_lo, &bins, seen(&ims), &prev)
            .into_iter().map(|(k, [s, w])| (k, s, w)).collect())
    }

    /// The (water, ice) pixels of a cell in one IMS day: the window's classes as the file has them (snowobs_ims_windows,
    /// its first row r0 and column c0), the cell's pixels (their rows and columns on the grid, mean ground heights m:
    /// snowobs_ground_ims). A pixel outside the window is not counted, nor one of the sea.
    #[pyfunction]
    pub fn snowice_ims(window: PyReadonlyArray2<'_, u8>, r0: i64, c0: i64, rows: PyReadonlyArray1<'_, i64>,
                       cols: PyReadonlyArray1<'_, i64>, z: PyReadonlyArray1<'_, i32>) -> PyResult<(u32, u32)> {
        let (w, r, c, z) = (window.as_array(), rows.as_array(), cols.as_array(), z.as_array());
        if r.len() != c.len() || r.len() != z.len() {
            return Err(PyValueError::new_err("snowice_ims: rows, cols and z differ in length"));
        }
        let at = |r: i64, c: i64| -> Option<u8> {
            w.get((usize::try_from(r - r0).ok()?, usize::try_from(c - c0).ok()?)).copied()
        };
        Ok(ims_pixels(r.iter().zip(c.iter()).zip(z.iter()).filter_map(|((&r, &c), &z)| Some((at(r, c)?, z)))))
    }

    /// The determinism check's hash (Linux / Windows must agree).
    #[pyfunction]
    pub fn snowice_selftest(seed: u64, cells: usize) -> u64 {
        selftest(seed, cells)
    }

    pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(snowice_rows, m)?)?;
        m.add_function(wrap_pyfunction!(snowice_ims, m)?)?;
        m.add_function(wrap_pyfunction!(snowice_selftest, m)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::snow::{lake_ice, rows, F_HOUR, F_MONTH, NF};

    /// selftest(1, 24), the same number on Linux and Windows (test_snowfield.py ICE_SELFTEST is the same one). NOT YET
    /// COMPUTED: this module was written without a build. The failing test prints it.
    const GOLDEN: Option<u64> = None;

    /// 6 sin over a day, 0.01 degC (its sum is 0).
    const DAY: [i32; 24] = [0, 155, 300, 424, 520, 580, 600, 580, 520, 424, 300, 155, 0, -155, -300, -424, -520, -580,
                            -600, -580, -520, -424, -300, -155];

    fn series(t: &[i32]) -> Vec<i32> {
        t.iter().enumerate().flat_map(|(i, &t)| {
            let mut r = [MISSING; NF];
            r[F_T2M] = t;
            r[F_HOUR] = (i % 24) as i32;
            r[F_MONTH] = 1;
            r
        }).collect()
    }

    fn days(mean: i32, swing: i32, n: usize) -> Vec<i32> {
        series(&(0..24 * n).map(|h| mean + DAY[h % 24] * swing / 600).collect::<Vec<_>>())
    }

    /// The shares at a cell's own height (row 0, 0 m) of one window.
    fn at_cell(f: &[i32], upto: usize, seen: Option<Seen>, prev: &[IceRow]) -> Vec<IceRow> {
        lake_rows(&rows(f), upto, 0, 4500, 0, &[0], seen, prev)
    }

    #[test]
    fn mild_frost_never_shows_ice() {
        // every hour of ten days, its own ten days before it: 0 degC, +-6, and +1 degC, +-6
        for mean in [0, 100] {
            let f = days(mean, 600, 21);
            let all = rows(&f);
            let (mut prev, mut hourly, mut flips) = (Vec::new(), -1, 0);
            for now in 240..=480 {
                let w = &all[now - 240..=now];
                prev = lake_rows(w, 240, 0, 4500, 0, &[0], None, &prev);
                assert_eq!(prev, [(0, [0, 0])], "hour {now} at {mean}");
                // (what the hourly sum would have drawn: the reason for the 24 hours)
                let s = lake_share(lake_ice(w, 240, &band_site(0, 0, 4500), 0)[1], hourly);
                flips += (hourly >= 0 && s != hourly) as i32;
                hourly = s;
            }
            assert!(flips >= 10, "{flips} changes hour by hour at {mean}");
        }
    }

    #[test]
    fn frost_only_ever_adds_ice() {
        // -5 degC, +-5: ten days from open water, a few steps up and none back
        let f = days(-500, 500, 10);
        let (mut prev, mut got) = (Vec::new(), vec![0]);
        for upto in 0..240 {
            prev = at_cell(&f, upto, None, &prev);
            if prev[0].1[0] != *got.last().unwrap() {
                got.push(prev[0].1[0]);
            }
        }
        assert_eq!(got, [0, 2, 4, 6, 8]);
    }

    #[test]
    fn shares_match_lake_share() {
        // a steady window: the 24 hours' lowest sum is the one a day earlier, by snow.rs's own formula
        for t in [-100, -300, -500, -1000, -2000] {
            let f = series(&[t; 240]);
            let r = rows(&f);
            let site = band_site(0, 0, 4500);
            for upto in [23, 40, 100, 239] {
                let [fdd, ice, _] = lake_ice(&r, upto - 23, &site, 0);
                assert_eq!(held_fdd(&r, upto, &site) / 24, fdd, "{t} degC, hour {upto}");
                assert_eq!(ice_mm(held_fdd(&r, upto, &site), false), ice);
                assert_eq!(at_cell(&f, upto, None, &[])[0].1[0], lake_share(ice, -1));
                assert_eq!(at_cell(&f, upto, None, &[(0, [4, 0])])[0].1[0], lake_share(ice, 4), "from the last one");
            }
            // deep snow on it, as snow.rs has it
            let ice = lake_ice(&r, 216, &site, 2000)[1];
            assert_eq!(lake_rows(&r, 239, 0, 4500, 0, &[SNOW_BIN], None, &[])[0].1[0], lake_share(ice, -1));
            assert_eq!(lake_rows(&r, 239, 0, 4500, 0, &[SNOW_BIN - 1], None, &[]), at_cell(&f, 239, None, &[]));
        }
    }

    #[test]
    fn higher_rows_freeze_first() {
        // +2 degC, +-4 at 450 m: the valley open, the lakes of the heights frozen, never less ice higher up
        let f = days(200, 400, 11);
        let got = lake_rows(&rows(&f), 239, 450, 4650, 0, &[0; 20], None, &[]);
        assert_eq!((got[0], got[3]), ((0, [0, 0]), (3, [0, 0])));
        assert_eq!(got[19].1, [8, 8]);
        for w in got.windows(2) {
            assert!(w[0].0 + 1 == w[1].0 && w[0].1[0] <= w[1].1[0] && w[0].1[1] <= w[1].1[1], "{got:?}");
        }
        assert!(got.iter().all(|r| r.1[1] <= r.1[0]), "a wide lake is never ahead: {got:?}");
    }

    #[test]
    fn wide_needs_three_times() {
        // -5 degC for ten days (217 h held): 18 cm on a small lake, 10 cm on a wide one
        let f = series(&[-500; 240]);
        let fdd = held_fdd(&rows(&f), 239, &band_site(0, 0, 4500));
        assert_eq!((ice_mm(fdd, false), ice_mm(fdd / WIDE_FDD, false)), (180, 102));
        assert_eq!(at_cell(&f, 239, None, &[]), [(0, [8, 6])]);
        // the wide lakes' ice of 216 held hours is the small ones' of 72
        let held = |n: usize| held_fdd(&rows(&f), 22 + n, &band_site(0, 0, 4500));
        assert_eq!((held(216) / WIDE_FDD, held(72)), (36_000, 36_000));
    }

    #[test]
    fn observed_open_beats_model() {
        // Lake Superior: ten days at -10 degC and open water on the maps
        let f = series(&[-1000; 240]);
        assert_eq!(at_cell(&f, 239, None, &[]), [(0, [8, 6])]);
        assert_eq!(at_cell(&f, 239, seen(&[(900, 10), (880, 30)]), &[]), [(0, [8, 0])]);
        // ... and ice seen where the model has little: the wide lakes at least 6, the small ones the model's
        let g = series(&[-50; 240]);
        assert_eq!(at_cell(&g, 239, None, &[]), [(0, [4, 2])]);
        assert_eq!(at_cell(&g, 239, seen(&[(10, 900), (30, 880)]), &[]), [(0, [4, 6])]);
        assert_eq!(at_cell(&series(&[-2500; 240]), 239, Some(Seen::Frozen), &[]), [(0, [8, 8])], "at least");
    }

    #[test]
    fn observed_needs_two_days() {
        let (open, ice, half) = ((9, 1), (1, 9), (5, 5));
        assert_eq!(seen(&[open, open]), Some(Seen::Open));
        assert_eq!(seen(&[ice, ice]), Some(Seen::Frozen));
        let model: [&[(u32, u32)]; 10] = [&[], &[open], &[ice], &[open, ice], &[ice, open], &[half, half], &[open, half],
                                          &[(3, 0), open], &[open, (3, 0)], &[(0, 0), (0, 0)]];
        for d in model {
            assert_eq!(seen(d), None, "{d:?}");
        }
        // the edges: 40 % and 60 % themselves, four pixels
        assert_eq!(seen(&[(6, 4), (4, 0)]), Some(Seen::Open));
        assert_eq!(seen(&[(4, 6), (0, 4)]), Some(Seen::Frozen));
        assert_eq!(seen(&[(599, 401), (6, 4)]), None);
        assert_eq!(seen(&[(401, 599), (4, 6)]), None);
    }

    #[test]
    fn no_ims_is_the_model() {
        // the southern hemisphere, a cell without wide water, land and snow pixels only
        let f = series(&[-1000; 240]);
        assert_eq!(seen(&[ims_pixels([(2, 100), (4, 100), (0, 100)].into_iter()); 2]), None);
        assert_eq!(at_cell(&f, 239, seen(&[]), &[]), at_cell(&f, 239, None, &[]));
        // the sea's pixels say nothing about the lakes behind the coast
        assert_eq!(ims_pixels([(1, 0), (1, SEA_Z - 1), (3, -5), (1, SEA_Z), (3, 183), (3, 183)].into_iter()), (1, 2));
    }

    #[test]
    fn short_window_is_open() {
        let f = series(&[-4000; 240]);
        assert_eq!(at_cell(&f, 22, None, &[]), [(0, [0, 0])], "23 hours known");
        assert!(at_cell(&f, 23, None, &[])[0].1[0] > 0, "24");
        assert_eq!(lake_rows(&[], 0, 0, 4500, 2, &[0, 0], None, &[]), [(2, [0, 0]), (3, [0, 0])]);
        assert!(lake_rows(&rows(&f), 239, 0, 4500, 0, &[], None, &[]).is_empty());
        // (past the window's end: its last hour)
        assert_eq!(at_cell(&f, usize::MAX, None, &[]), at_cell(&f, 239, None, &[]));
    }

    #[test]
    fn missing_fields() {
        // hours without a temperature are no frost, not even high above the cell (a 0 degC there lapses to -11)
        let none = series(&[MISSING; 240]);
        assert_eq!(lake_rows(&rows(&none), 239, 0, 4500, 13, &[0], None, &[]), [(13, [0, 0])]);
        // 23 known hours in ten days: open; a gap in a cold spell holds its sum
        let mut t = [MISSING; 240];
        t[..23].fill(-4000);
        assert_eq!(at_cell(&series(&t), 239, None, &[]), [(0, [0, 0])]);
        t[23] = -4000;
        assert_eq!(held_fdd(&rows(&series(&t)), 239, &band_site(0, 0, 4500)), 24 * 4000);
        // the other fields are not read
        let (mut f, g) = (series(&[-700; 240]), series(&[-700; 240]));
        for r in f.chunks_exact_mut(NF) {
            r[crate::snow::F_PRECIP] = 300;
            r[crate::snow::F_TD] = -900;
            r[crate::snow::F_DEPTH] = 800;
        }
        assert_eq!(at_cell(&f, 239, None, &[]), at_cell(&g, 239, None, &[]));
    }

    #[test]
    fn golden_hash() {
        let h = selftest(1, 24);
        assert_eq!(h, selftest(1, 24));
        assert_ne!(h, selftest(2, 24));
        assert_eq!(Some(h), GOLDEN, "write it into GOLDEN and test_snowfield.py's ICE_SELFTEST, on both platforms alike");
    }
}
