//! Real wet roads without winter. One blocking worker owns the forecast
//! cache. Each driver still gets their own plow regime and site altitude.
use super::{
    derive::Point,
    hourly::{hour_index, Forcing, Request},
    present::{self, Output, State},
    snow_tracker::Job,
};
use serde_json::Value;
use std::collections::VecDeque;

const CACHE_MAX: usize = 64;
// 24 past + 6 forecast hours per cell. Charge the original time array
// length, since even invalid stamps can consume reserved vector capacity.
const ROW_BUDGET: usize = CACHE_MAX * (24 + 6);

struct Entry {
    cell: Point,
    slot: i64,
    stamps: usize,
    data: Forcing,
}

#[derive(Default)]
pub struct Wet {
    cache: VecDeque<Entry>,
    stamps: usize,
}

impl Wet {
    /// Errors carry the provider's requested retry delay in seconds.
    /// The per-driver tracker applies its own minimum backoff.
    pub fn get(
        &mut self,
        job: &Job,
        mut now: impl FnMut() -> f64,
        mut regime: impl FnMut(f64, f64) -> i64,
        mut fetch: impl FnMut(f64, f64, i64, i64) -> Result<Value, f64>,
    ) -> Result<State, f64> {
        let (lat, lon) = job.pose.point;
        let request = Request::new(lat, lon, now(), false, false);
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
                winter: false,
                look: false,
                prev_banks: None,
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
        if stamps <= ROW_BUDGET {
            while self.cache.len() >= CACHE_MAX || self.stamps + stamps > ROW_BUDGET {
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
            assert_eq!((lat,lon,past,ahead),(1.,2.,24,6));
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
