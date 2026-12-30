//! Hourly roads, with or without winter. One blocking worker owns the forecast
//! cache. Each driver still gets their own plow regime and site altitude.
use super::{
    derive::Point,
    hourly::{hour_index, Forcing, Request, AHEAD},
    present::{self, Output, State},
    snow_tracker::Job,
};
use serde_json::Value;
use std::collections::VecDeque;

const CACHE_MAX: usize = 64;
// 24 past hours and the forecast per cell. Charge the original time array
// length, since even invalid stamps can consume reserved vector capacity.
const ROW_BUDGET: usize = CACHE_MAX * (24 + AHEAD);
const WINTER_BUDGET: usize = CACHE_MAX * (240 + AHEAD);

struct Entry {
    cell: Point,
    slot: i64,
    stamps: usize,
    data: Forcing,
}

#[derive(Default)]
pub struct Forecasts<const WINTER: bool> {
    cache: VecDeque<Entry>,
    stamps: usize,
}

/// Separate types prevent mixing the 24-hour and 240-hour histories
/// even if the same cell and UTC slot are requested in both modes.
pub type Wet = Forecasts<false>;
pub type Winter = Forecasts<true>;

impl Wet {
    /// Errors carry the provider's requested retry delay in seconds.
    /// The per-driver tracker applies its own minimum backoff.
    pub fn get(
        &mut self,
        job: &Job,
        now: impl FnMut() -> f64,
        regime: impl FnMut(f64, f64) -> i64,
        fetch: impl FnMut(f64, f64, i64, i64) -> Result<Value, f64>,
    ) -> Result<State, f64> {
        self.render(job, None, now, regime, fetch)
    }
}

impl Winter {
    /// A pack-free winter site. Pass the last committed bank bins for
    /// road appearance, or None when road appearance is disabled.
    pub fn get(
        &mut self,
        job: &Job,
        banks: Option<&[i64; 5]>,
        now: impl FnMut() -> f64,
        regime: impl FnMut(f64, f64) -> i64,
        fetch: impl FnMut(f64, f64, i64, i64) -> Result<Value, f64>,
    ) -> Result<State, f64> {
        self.render(job, banks, now, regime, fetch)
    }
}

impl<const WINTER: bool> Forecasts<WINTER> {
    fn render(
        &mut self,
        job: &Job,
        banks: Option<&[i64; 5]>,
        mut now: impl FnMut() -> f64,
        mut regime: impl FnMut(f64, f64) -> i64,
        mut fetch: impl FnMut(f64, f64, i64, i64) -> Result<Value, f64>,
    ) -> Result<State, f64> {
        let (lat, lon) = job.pose.point;
        let request = Request::new(lat, lon, now(), WINTER, false);
        // The slot is the worker's start hour. Read the clock a second
        // time for the current row, since a fetch can span an hour change.
        let mut render = |data: &Forcing| {
            let window = data.window(false);
            let i = hour_index(window.times, now());
            let output = Output {
                t: window.times[i],
                lat: window.cell.0,
                lon: window.cell.1,
                z_site: job.site_m,
                z_cell: window.z_cell,
                regime: regime(lat, lon),
                src: "real",
                winter: WINTER,
                look: banks.is_some(),
                prev_banks: banks.map(|bins| bins.as_slice()),
            };
            present::message(window.rows, i, job.previous_bin, 0, output).map_err(|_| 0.)
        };
        if let Some(hit) = self
            .cache
            .iter()
            .rev()
            .find(|e| e.slot == request.slot && e.cell == request.cell)
        {
            return render(&hit.data);
        }
        let (past, ahead) = request.hours();
        let (stamps, data) = {
            let om = fetch(request.cell.0, request.cell.1, past, ahead)?;
            let stamps = om["hourly"]["time"].as_array().map_or(0, Vec::len);
            (stamps, request.parse(&om).map_err(|_| 0.)?)
        };
        let result = render(&data)?;
        // Keep a FIFO, not an LRU. Unusually long valid forecasts can
        // serve this driver without evicting the entire working set.
        let limit = if WINTER { WINTER_BUDGET } else { ROW_BUDGET };
        if stamps <= limit {
            while self.cache.len() >= CACHE_MAX || self.stamps + stamps > limit {
                self.stamps -= self.cache.pop_front().unwrap().stamps;
            }
            self.cache.push_back(Entry {
                cell: request.cell,
                slot: request.slot,
                stamps,
                data,
            });
            self.stamps += stamps;
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::super::snow_tracker::{Pose, Tracker};
    use super::*;
    use serde_json::json;

    fn job(point: Point, altitude: f64) -> Job {
        Tracker::<()>::default()
            .begin(
                Pose {
                    point,
                    altitude,
                    anchor: 1,
                },
                0.,
            )
            .job
            .unwrap()
    }

    #[test]
    fn share_only_forecasts_and_select_the_row_after_fetch() {
        let mut wet = Wet::default();
        let first = job((1.02, 2.04), 125.);
        let mut clock = [3599.9, 3600.1].into_iter();
        let state = wet.get(&first, || clock.next().unwrap(), |lat, lon| {
            assert_eq!((lat,lon), first.pose.point);
            2
        }, |lat,lon,past,ahead| {
            assert_eq!((lat,lon,past,ahead),(1.,2.,24,7));
            Ok(json!({"hourly":{"time":[0,3600],"temperature_2m":[-4,8]},"elevation":120.5}))
        }).unwrap();
        let msg = state.message;
        assert_eq!(msg["t"], 3600);
        assert_eq!(msg["lat"], 1.);
        assert_eq!(msg["lon"], 2.);
        assert_eq!(msg["elevM"], 120);
        assert_eq!(msg["cellElevM"], 120);
        assert_eq!(msg["regime"], 2);
        assert_eq!(msg["winter"], false);
        assert!(state.look.is_none());
        let second = job((0.99, 1.98), 245.);
        let cached = wet
            .get(
                &second,
                || 3599.,
                |lat, lon| {
                    assert_eq!((lat, lon), second.pose.point);
                    4
                },
                |_, _, _, _| panic!("cached cell"),
            )
            .unwrap();
        assert_eq!(cached.message["t"], 0);
        assert_eq!(cached.message["regime"], 4);
        assert_eq!(cached.message["elevM"], 240);
        let error = wet
            .get(&second, || 3600., |_, _| 0, |_, _, _, _| Err(87.))
            .err();
        assert_eq!(error, Some(87.));
        assert_eq!(
            wet.get(&second, || 3600., |_, _| 0, |_, _, _, _| Ok(json!({})))
                .err(),
            Some(0.)
        );
        assert_eq!(wet.cache.len(), 1);
    }

    #[test]
    fn winter_reuses_only_the_weather_across_drivers() {
        let mut winter = Winter::default();
        let a = job((44.01, 6.99), 320.);
        let b = job((44.02, 7.01), 1420.);
        let state=winter.get(&a,Some(&[-1;5]),||1.,|_,_|2,|lat,lon,past,ahead| {
            assert_eq!((lat,lon,past,ahead),(44.,7.,240,7));
            Ok(json!({"hourly":{"time":[0,3600],"temperature_2m":[-10.,3.],"snowfall":[9.,0.]},"elevation":520}))
        }).unwrap();
        assert_eq!(state.message["winter"], true);
        assert_eq!(state.parts.bands.len(), 8);
        assert!(state.look.is_some());
        let second = winter
            .get(
                &b,
                None,
                || 1.,
                |_, _| 4,
                |_, _, _, _| panic!("cached cell"),
            )
            .unwrap();
        assert_eq!(second.message["elevM"], 1420);
        assert_eq!(second.message["regime"], 4);
        assert!(second.look.is_none());
        assert_eq!(winter.stamps, 2);
    }

    #[test]
    fn winter_retains_at_most_64_full_windows() {
        let mut winter = Winter::default();
        let driver = job((45., 25.), 0.);
        let readings = json!({"hourly":{"time":vec![0;247]}});
        for h in 0..=CACHE_MAX {
            winter
                .get(
                    &driver,
                    None,
                    || (h * 3600) as f64,
                    |_, _| 0,
                    |_, _, _, _| Ok(readings.clone()),
                )
                .unwrap();
        }
        assert_eq!(winter.cache.len(), CACHE_MAX);
        assert_eq!(winter.cache.front().unwrap().slot, 1);
        assert_eq!(winter.stamps, WINTER_BUDGET);
    }

    #[test]
    fn full_answers_of_todays_requests_fill_the_cache() {
        fn kept<const WINTER: bool>() -> usize {
            let mut forecasts = Forecasts::<WINTER>::default();
            let driver = job((45., 25.), 0.);
            for h in 0..=CACHE_MAX {
                forecasts
                    .render(
                        &driver,
                        None,
                        || (h * 3600) as f64,
                        |_, _| 0,
                        |_, _, past, ahead| {
                            Ok(json!({"hourly":{"time":vec![0; (past + ahead) as usize]}}))
                        },
                    )
                    .unwrap();
            }
            forecasts.cache.len()
        }
        assert_eq!((kept::<false>(), kept::<true>()), (CACHE_MAX, CACHE_MAX));
    }

    #[test]
    fn fifo_and_row_limits() {
        let mut wet = Wet::default();
        let driver = job((0., 0.), 0.);
        let insert = |wet: &mut Wet, hour: usize, rows| {
            wet.get(
                &driver,
                || (hour * 3600) as f64,
                |_, _| 0,
                |_, _, _, _| Ok(json!({"hourly":{"time":vec![0;rows]}})),
            )
            .unwrap();
        };
        for h in 0..CACHE_MAX {
            insert(&mut wet, h, 1);
        }
        insert(&mut wet, 0, 1);
        insert(&mut wet, CACHE_MAX, 1);
        assert_eq!(wet.cache.len(), CACHE_MAX);
        assert_eq!(wet.cache.front().unwrap().slot, 1);
        insert(&mut wet, CACHE_MAX + 1, ROW_BUDGET - 1);
        assert_eq!(wet.cache.len(), 2);
        assert_eq!(wet.stamps, ROW_BUDGET);
        insert(&mut wet, CACHE_MAX + 2, ROW_BUDGET + 1);
        assert_eq!(wet.cache.len(), 2);
        assert_eq!(wet.stamps, ROW_BUDGET);
    }
}
