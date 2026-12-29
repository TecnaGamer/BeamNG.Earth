//! Lake ice by height (local weather S1; ~/bnge-tests/weather-1228-docs/LAKE-ICE-PLAN.md section 3): for one forcing cell,
//! the share 0..8 of its small and of its wide lakes frozen and white at every band row of its snow table
//! (snowfield.rs), from the cell's own hours and the satellites' map. The photos draw it (snowlook.rs: the two last
//! columns of an S1 table). By height, as an alpine lake freezes weeks before the valley's (the idea is OmdevShastri's,
//! PR #1715; no code of it is here).
//!
//!   - thickness by freezing degree-days, snow.rs lake_ice's formula, but from the LOWEST sum of the last 24 hours: ice
//!     that a mild afternoon takes away again is never drawn (at 0 degC, +-6, the hourly sum changed the share twice a
//!     day, and every change makes photos again);
//!   - once a day: always the DAY_H hours up to the last midnight UTC (day_window), whatever the hour, so a cell's rows,
//!     which cross their edges at any hour, all move at one;
//!   - the share by snow::lake_share, its 15 % hysteresis from the share last published;
//!   - a wide lake needs WIDE_FDD times the degree-days (its size and, unknown to us, its depth), and where the IMS maps
//!     saw it on both of the newest two days, open water or ice, they beat the model. That answer outlives the maps by
//!     SEEN_KEEP_D days (observe): a day's map missing, or two that disagree, move no lake;
//!   - seen frozen, the small ones are too: they freeze first;
//!   - and it stands beyond its cell: a cell in which the maps have no lake (Lakes.known) does not bring the model's ice
//!     into a lake next door (snowlook.rs wide_ice, by the flag in the cell's table, which a cell without snow has too).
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
/// The least share of a cell's lakes when the maps saw its wide ones frozen: two days running most of the lakes' pixels
/// were ice, so they are closed over, whatever ten days of frost can tell of a winter's ice; the small ones freeze first.
pub const SEEN_ICE: i64 = 8;
/// Days the maps' last answer stands after the newer of its two maps, while they give no other. The newest map is mostly
/// a day old, and one up to 4 days old still counts as the newest (snowfield.py IMS_DAYS_BACK), so an answer from maps
/// the snow itself would use never lapses, and one more day: one missing map (it takes two days to have an agreeing pair
/// again) never does either. No longer: a wide lake can freeze over or break up within a week.
pub const SEEN_KEEP_D: i64 = 5;
/// The hours of forcing the ice of a day is made from: the 240 before now that every evaluation has (snowfield.py PAST_H)
/// less the up to 23 since midnight and the one before.
pub const DAY_H: usize = 216;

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

/// The newest two maps' (water, ice) pixels (newest first) as one answer: only when both have OBS_MIN_PIX pixels and
/// agree; else None.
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

/// A cell's wide lakes by the maps, kept from one evaluation to the next.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Lakes {
    /// The maps have a lake in the cell (OBS_MIN_PIX pixels of water or ice in the newest one).
    pub known: bool,
    /// Their last answer, and the day (a running number) of the newer of its two maps.
    pub seen: Option<Seen>,
    pub day: i64,
}

/// What the maps say of a cell's wide lakes today (a day number), from the newest ones had (their day, water and ice
/// pixels; newest first) and what they said before: two that agree, a new answer; none, one or two that do not, the last
/// one for SEEN_KEEP_D days from its map, then the model's. A cell without a lake on the newest map has no answer.
pub fn observe(maps: &[(i64, u32, u32)], today: i64, last: Lakes) -> Lakes {
    let known = maps.first().map_or(last.known, |m| m.1 as i64 + m.2 as i64 >= OBS_MIN_PIX);
    let kept = last.seen.filter(|_| (0..=SEEN_KEEP_D).contains(&(today - last.day)));
    let days: Vec<(u32, u32)> = maps.iter().map(|m| (m.1, m.2)).collect();
    match (known, seen(&days)) {
        (false, _) => Lakes::default(),
        (true, Some(s)) => Lakes { known, seen: Some(s), day: maps[0].0 },
        (true, None) => Lakes { known, seen: kept, day: if kept.is_some() { last.day } else { 0 } },
    }
}

/// The records the ice of an hour is made from: the DAY_H up to the last midnight UTC, from the current one's index and
/// its hour of the day UTC. The same ones all day long.
pub fn day_window(upto: usize, utc_hour: usize) -> std::ops::Range<usize> {
    let end = (upto + 1).saturating_sub(utc_hour);
    end.saturating_sub(DAY_H)..end
}

/// The lowest and the highest ground (m) of a cell's map pixels (their mean heights z, their centres 1e-5 deg) in a box
/// (south, west, north, east, 1e-5 deg), or None: no pixel there.
pub fn heights(z: impl Iterator<Item = (i32, i32, i32)>, bbox: (i32, i32, i32, i32)) -> Option<(i32, i32)> {
    let (s, w, n, e) = bbox;
    z.filter(|&(_, la, lo)| la >= s && la <= n && lo >= w && lo <= e)
        .fold(None, |m, (z, _, _)| Some(m.map_or((z, z), |(a, b): (i32, i32)| (a.min(z), b.max(z)))))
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
        let (small, wide) = match seen {
            Some(Seen::Open) => (small, 0),
            Some(Seen::Frozen) => (small.max(SEEN_ICE), wide.max(SEEN_ICE)),
            None => (small, wide),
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
        let mut prev: Vec<IceRow> = Vec::new();
        let mut lakes = Lakes::default();
        for (i, upto) in [60, 120, 239, 245].into_iter().enumerate() {
            let maps: Vec<(i64, u32, u32)> = (0..next(3)).map(|d| (3 * i as i64 - d, next(12) as u32, next(12) as u32))
                .collect();
            lakes = observe(&maps, 3 * i as i64 + 1, lakes);
            let w = day_window(upto, next(24) as usize);
            prev = lake_rows(&recs[w], usize::MAX, z_cell, lat_e2, k_lo, &bins, lakes.seen, &prev);
            h.add(lakes.known as i64 + 2 * lakes.seen.map_or(0, |s| 1 + s as i64));
            h.add(lakes.day);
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

    /// (known, the answer: -1 none, 0 open, 1 frozen, its day): Lakes as Python keeps it.
    type LakesArg = (bool, i32, i64);

    /// A cell's lake ice today: forcing [n x NF] int32 (snow.rs layout), the current row and its hour of the day UTC, the
    /// cell (model ground m, latitude x 100), its snow table (k_lo and the rows of snowfield_table), the newest maps
    /// (their day number, snowice_ims of them), newest first, today's day number, what they said last (this function's,
    /// or None) and the rows last published (this function's, or none). Returns ([(row k, small lakes' share 0..8, wide
    /// lakes')], what the maps say now).
    #[pyfunction]
    #[pyo3(signature = (forcing, upto, utc_hour, z_cell, lat_e2, k_lo, table, maps=Vec::new(), today=0, last=None,
                        prev=Vec::new()))]
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    pub fn snowice_rows(forcing: PyReadonlyArray2<'_, i32>, upto: usize, utc_hour: usize, z_cell: i32, lat_e2: i32,
                        k_lo: i32, table: Vec<Vec<i64>>, maps: Vec<(i64, u32, u32)>, today: i64, last: Option<LakesArg>,
                        prev: Vec<(i32, i64, i64)>) -> PyResult<(Vec<(i32, i64, i64)>, LakesArg)> {
        let a = forcing.as_array();
        if a.ncols() != NF {
            return Err(PyValueError::new_err(format!("snowice_rows: forcing needs {NF} columns, has {}", a.ncols())));
        }
        if table.iter().any(|r| r.len() != ROW_COLS) {
            return Err(PyValueError::new_err(format!("snowice_rows: the table's rows need {ROW_COLS} columns")));
        }
        if upto >= a.nrows().max(1) || utc_hour > 23 {
            return Err(PyValueError::new_err("snowice_rows: the current row past the forcing, or an hour past 23"));
        }
        let f: Vec<i32> = a.iter().copied().collect();
        let recs = crate::snow::rows(&f);
        let w = day_window(upto, utc_hour);
        let recs = &recs[w.start.min(recs.len())..w.end.min(recs.len())];
        // (a lake is flat: between the slopes facing the pole and the equator)
        let bins: Vec<i64> = table.iter().map(|r| (r[2] + r[4]) / 2).collect();
        let prev: Vec<IceRow> = prev.iter().map(|&(k, s, w)| (k, [s, w])).collect();
        let last = last.map_or(Lakes::default(), |(known, s, day)| Lakes {
            known,
            seen: match s { 0 => Some(Seen::Open), 1 => Some(Seen::Frozen), _ => None },
            day,
        });
        let now = observe(&maps, today, last);
        let out = lake_rows(recs, usize::MAX, z_cell, lat_e2, k_lo, &bins, now.seen, &prev);
        Ok((out.into_iter().map(|(k, [s, w])| (k, s, w)).collect(),
            (now.known, now.seen.map_or(-1, |s| s as i32), now.day)))
    }

    /// heights() of a cell's map pixels (z m, latitude and longitude 1e-5 deg: snowobs_ground_ims) in a box (south, west,
    /// north, east, 1e-5 deg).
    #[pyfunction]
    pub fn snowice_heights(z: PyReadonlyArray1<'_, i32>, lat: PyReadonlyArray1<'_, i32>, lon: PyReadonlyArray1<'_, i32>,
                           bbox: (i32, i32, i32, i32)) -> PyResult<Option<(i32, i32)>> {
        let (z, la, lo) = (z.as_array(), lat.as_array(), lon.as_array());
        if z.len() != la.len() || z.len() != lo.len() {
            return Err(PyValueError::new_err("snowice_heights: z, lat and lon differ in length"));
        }
        Ok(heights(z.iter().zip(la.iter()).zip(lo.iter()).map(|((&z, &a), &o)| (z, a, o)), bbox))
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
        m.add_function(wrap_pyfunction!(snowice_heights, m)?)?;
        m.add_function(wrap_pyfunction!(snowice_selftest, m)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::snow::{lake_ice, rows, F_HOUR, F_MONTH, NF};

    /// selftest(1, 24), the same number on Linux and Windows (test_snowfield.py ICE_SELFTEST is the same one).
    const GOLDEN: u64 = 18160971306896616766;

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
        // ... and ice seen where the model has little: closed, the wide lakes and with them the small ones
        let g = series(&[-50; 240]);
        assert_eq!(at_cell(&g, 239, None, &[]), [(0, [4, 2])]);
        assert_eq!(at_cell(&g, 239, seen(&[(10, 900), (30, 880)]), &[]), [(0, [8, 8])]);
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
    fn a_missing_day_keeps_what_the_maps_said() {
        let (open, ice) = (|d: i64| (d, 9, 1), |d: i64| (d, 1, 9));
        let first = observe(&[open(10), open(9)], 11, Lakes::default());
        assert_eq!(first, Lakes { known: true, seen: Some(Seen::Open), day: 10 });
        // day 11 has no map; day 12 has one, but not the day before it; day 13's makes a pair again
        let gap = observe(&[open(10), open(9)], 12, first);
        let one = observe(&[open(12)], 13, gap);
        assert_eq!((gap, one), (first, first));
        assert_eq!(observe(&[open(13), open(12)], 14, one), Lakes { day: 13, ..first });
        // none at all (the host down), and maps that disagree or half and half: the same, for SEEN_KEEP_D days
        for maps in [&[][..], &[ice(14), open(13)], &[(14, 5, 5), (13, 5, 5)], &[ice(14)]] {
            assert_eq!(observe(maps, 10 + SEEN_KEEP_D, first), first, "{maps:?}");
            let late = observe(maps, 10 + SEEN_KEEP_D + 1, first);
            assert_eq!(late, Lakes { known: true, seen: None, day: 0 }, "{maps:?}");
            assert_eq!(observe(maps, 40, late), late);
        }
        // the lake freezes: two days of ice are a new answer at once
        assert_eq!(observe(&[ice(12), ice(11)], 13, first), Lakes { known: true, seen: Some(Seen::Frozen), day: 12 });
        // a clock set back is no reason to keep one; a cell without a lake has no answer
        assert_eq!(observe(&[], 9, first).seen, None);
        assert_eq!(observe(&[(12, 2, 1), (11, 9, 0)], 13, first), Lakes::default());
        assert_eq!(observe(&[], 0, Lakes::default()), Lakes::default());
        // the reader's case: Lake Superior at -10 degC, open on the maps, then one day's map missing
        let f = series(&[-1000; 240]);
        assert_eq!(at_cell(&f, 239, one.seen, &[(0, [8, 0])]), [(0, [8, 0])]);
        assert_eq!(at_cell(&f, 239, None, &[(0, [8, 0])]), [(0, [8, 6])], "(without the memory)");
    }

    #[test]
    fn one_answer_a_day() {
        // the same hours whatever the hour of the day, once ten days are had
        let w = day_window(240, 0);
        assert_eq!((w.clone(), w.len()), (25..241, DAY_H));
        for h in 0..24 {
            assert_eq!(day_window(240 + h, h), w);
            assert_eq!(day_window(240, h).len(), DAY_H, "the window begins ten days before now");
        }
        assert_eq!((day_window(5, 0), day_window(5, 6), day_window(5, 9)), (0..6, 0..0, 0..0));
        // a cold front, hour by hour: every row's changes come at midnight, and the ice never waits past the next one
        let f = series(&(0..480).map(|h: usize| 600 - 9 * h.clamp(200, 300) as i32 + 1800 + DAY[h % 24] / 2).collect::<Vec<_>>());
        let all = rows(&f);
        let (mut prev, mut n) = (Vec::new(), 0);
        for now in 240..480 {
            let r = &all[now - 240..=now];
            let new = lake_rows(&r[day_window(240, now % 24)], usize::MAX, 450, 4500, 2, &[0; 12], None, &prev);
            if !prev.is_empty() && new != prev {
                assert_eq!(now % 24, 0, "hour {now}");
                n += 1;
            }
            prev = new;
        }
        assert!((2..=9).contains(&n), "{n} days with a change");
    }

    #[test]
    fn heights_of_a_box() {
        let px = [(183, 0, 0), (420, 10, 10), (900, 50, 50)];
        assert_eq!(heights(px.into_iter(), (0, 0, 10, 10)), Some((183, 420)));
        assert_eq!(heights(px.into_iter(), (5, 5, 60, 60)), Some((420, 900)));
        assert_eq!(heights(px.into_iter(), (11, 11, 20, 20)), None);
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
        assert_eq!(h, GOLDEN, "write it into GOLDEN and test_snowfield.py's ICE_SELFTEST, on both platforms alike");
    }
}
