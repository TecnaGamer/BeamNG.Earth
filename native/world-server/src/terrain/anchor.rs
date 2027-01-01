//! One immutable local frame per anchor. All terrain workers for that frame
//! use its first successful height survey, even if the provider later changes.
use super::{
    resident::{Error, Tiles},
    zoom::{self, Zooms},
};
use crate::geodesy::Frame;
use std::sync::{Mutex, OnceLock};

pub const VIEW_QUANTUM: f64 = 1.0 / 32.0;

pub struct Anchor {
    place: (f64, f64),
    frame: Frame,
    zooms: Zooms,
    block_m: f64,
    quantum: OnceLock<f64>,
    survey: Mutex<()>,
}

impl Anchor {
    pub fn new(lat: f64, lon: f64, cells: u32, fine: u32, block_m: f64) -> Self {
        Self {
            place: (lat, lon),
            frame: Frame::new(lat, lon, 0.),
            zooms: zoom::plan(lat, cells, fine),
            block_m,
            quantum: OnceLock::new(),
            survey: Mutex::new(()),
        }
    }

    /// A view-only anchor never hosts a driveable terrain block. Its
    /// fixed quantum lets the far field start without a relief survey.
    pub fn view(lat: f64, lon: f64, cells: u32, fine: u32, block_m: f64) -> Self {
        let mut anchor = Self::new(lat, lon, cells, fine, block_m);
        anchor.quantum = OnceLock::from(VIEW_QUANTUM);
        anchor
    }

    /// The exact latitude and longitude the frame was made from.
    pub fn place(&self) -> (f64, f64) {
        self.place
    }

    pub fn frame(&self) -> &Frame {
        &self.frame
    }

    pub fn zooms(&self) -> Zooms {
        self.zooms
    }

    pub fn surveyed(&self) -> bool {
        self.quantum.get().is_some()
    }

    /// Acquire the z10 layer only inside the winning worker. Missing tiles,
    /// cancellation and other errors leave the next worker free to retry.
    /// Keep only the quantum once the survey finishes, never a tile or grid.
    pub fn quantum<'a>(
        &self,
        tiles: impl FnOnce() -> Result<Tiles<'a>, Error>,
        cancel: impl Fn() -> bool,
    ) -> Result<f64, Error> {
        if let Some(&q) = self.quantum.get() {
            return Ok(q);
        }
        let _guard = self.survey.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(&q) = self.quantum.get() {
            return Ok(q);
        }
        if cancel() {
            return Err(Error::Cancelled);
        }
        let q = tiles()?.survey(&self.frame, self.block_m, &cancel)?;
        if cancel() {
            return Err(Error::Cancelled);
        }
        Ok(*self.quantum.get_or_init(|| q))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::{
            atomic::{AtomicUsize, Ordering},
            Barrier,
        },
        thread,
    };

    fn flat(pixels: &[f32]) -> Result<Tiles<'_>, Error> {
        let mut grid = Tiles::new(10)?;
        for x in 511..=512 {
            for y in 511..=512 {
                grid.insert(x, y, pixels)?;
            }
        }
        Ok(grid)
    }

    #[test]
    fn concurrent_workers_acquire_one_survey() {
        let a = Anchor::new(0., 0., 64, 16, 1024.);
        let start = Barrier::new(8);
        let calls = AtomicUsize::new(0);
        let pixels = vec![100.; 512 * 512];
        thread::scope(|s| {
            for _ in 0..8 {
                s.spawn(|| {
                    start.wait();
                    let q = a.quantum(
                        || {
                            calls.fetch_add(1, Ordering::Relaxed);
                            flat(&pixels)
                        },
                        || false,
                    );
                    assert_eq!(q, Ok(1. / 1024.));
                });
            }
        });
        assert_eq!(calls.load(Ordering::Relaxed), 1);
        drop(pixels);
        assert_eq!(a.quantum(|| unreachable!(), || false), Ok(1. / 1024.));
    }

    #[test]
    fn anchors_at_the_same_place_survey_their_own_block_size() {
        // A 5 m rise per z10 pixel at the equator is about 65 m per km.
        // The horizontal relief of two kilometres exceeds a 1/512 m block.
        let ramp: Vec<_> = (0..512 * 512)
            .map(|i| ((i % 512) as f32 - 512.) * 5.)
            .collect();
        let east: Vec<_> = ramp.iter().map(|v| v + 2560.).collect();
        let grid = || {
            let mut grid = Tiles::new(10)?;
            for y in 511..=512 {
                grid.insert(511, y, &ramp)?;
                grid.insert(512, y, &east)?;
            }
            Ok(grid)
        };
        let short = Anchor::new(0., 0., 64, 16, 1024.);
        let long = Anchor::new(0., 0., 64, 16, 2048.);
        assert_eq!(short.quantum(grid, || false), Ok(1. / 512.));
        assert_eq!(long.quantum(grid, || false), Ok(1. / 256.));
    }

    #[test]
    fn missing_or_cancelled_survey_can_be_retried() {
        let a = Anchor::new(0., 0., 32, 15, 2048.);
        assert_eq!(a.zooms().levels[0], 15);
        assert_eq!(a.frame().coordinates(0., 0.), (0., 0.));
        assert_eq!(a.quantum(|| unreachable!(), || true), Err(Error::Cancelled));
        assert!(matches!(
            a.quantum(|| Tiles::new(10), || false),
            Err(Error::Missing { zoom: 10, .. })
        ));
        let pixels = vec![0.; 512 * 512];
        let checks = std::cell::Cell::new(0);
        assert_eq!(
            a.quantum(
                || flat(&pixels),
                || {
                    checks.set(checks.get() + 1);
                    checks.get() > 10
                }
            ),
            Err(Error::Cancelled)
        );
        assert_eq!(a.quantum(|| flat(&pixels), || false), Ok(1. / 1024.));
    }
}
