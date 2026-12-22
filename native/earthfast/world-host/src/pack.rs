//! Immutable snowpack.v1 session and point replay. Local I/O is restricted
//! to the weather worker. All drivers share the same decoded shard cache.
pub mod cache;
mod disk;
#[cfg(feature = "snowpack-field")]
pub mod field;
pub mod selection;
#[cfg(feature = "snowpack-field")]
pub mod window;

use crate::{
    snowpack::{self, shard_of, Shard, ShardRef, CELLS_X, CELLS_Y},
    weather::{
        hourly::core::Parts,
        present::{self, Output, State},
    },
};
use cache::{Cache, Failure};
use selection::Pin;
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

pub struct Pack {
    pin: Pin,
    root: PathBuf,
    content_addressed: bool,
    cache: Cache,
}

pub struct Reading {
    pub state: State,
    /// Only a temporary failure for an in-window manifest key needs a retry.
    pub pending: bool,
}

fn cell_of(lat: f64, lon: f64) -> (u16, u16) {
    let x = ((lon + 180.) * 4.).floor().rem_euclid(f64::from(CELLS_X));
    let y = ((90. - lat) * 4.).floor().clamp(0., f64::from(CELLS_Y - 1));
    (x as u16, y as u16)
}

impl Pack {
    pub fn local(root: &Path, now: f64) -> Option<Self> {
        let root = root.canonicalize().ok()?;
        let pin = Pin::local(&root, now)?;
        Some(Self::from_pin(root, pin))
    }

    pub fn from_pin(root: PathBuf, pin: Pin) -> Self {
        Self {
            pin,
            root,
            content_addressed: false,
            cache: Cache::default(),
        }
    }

    pub fn pin(&self) -> &Pin {
        &self.pin
    }
    pub fn cache(&self) -> &Cache {
        &self.cache
    }

    fn fetch(&self, reference: &ShardRef) -> Result<Shard, Failure> {
        let e = self.pin.entry();
        // A local producer can finish writing a short file between reads.
        // A damaged immutable cache entry stays untouched until the next retry.
        let attempts = if self.content_addressed { 1 } else { 2 };
        for _ in 0..attempts {
            let data = if self.content_addressed {
                self.read_cached(reference)
            } else {
                self.pin.read_bounded(&self.root, reference)
            }
            .ok_or(Failure::Transient)?;
            if data.len() == reference.size as usize && snowpack::sha256(&data) == reference.sha256
            {
                return snowpack::decode_shard_unhashed(
                    &data,
                    reference.x,
                    reference.y,
                    e.h0,
                    e.hours,
                )
                .map_err(|_| Failure::Permanent);
            }
        }
        Err(Failure::Transient)
    }

    pub fn shard(&self, key: (u16, u16)) -> Option<Arc<Shard>> {
        let reference = self.pin.reference(key)?;
        self.cache.load(key, || self.fetch(reference))
    }

    pub fn get(
        &self,
        lat: f64,
        lon: f64,
        z_site: i32,
        now: f64,
        look: bool,
    ) -> Result<Reading, &'static str> {
        if !lat.is_finite() || !lon.is_finite() {
            return Err("snow: invalid location");
        }
        let (ci, cj) = cell_of(lat, lon);
        let key = shard_of(ci, cj);
        let mut pending = false;
        let point = self.pin.hour(now).and_then(|hour| {
            let Some(shard) = self.shard(key) else {
                pending = self.pin.reference(key).is_some() && self.cache.retryable(key);
                return None;
            };
            let cell = shard.cell(ci, cj)?;
            let (ground, roads) = std::panic::catch_unwind(|| cell.point(hour, z_site))
                .unwrap_or_else(|_| {
                    self.cache.fail_shard(key);
                    None
                })?;
            Some((
                ground.to_vec(),
                Parts::road_rows(&roads),
                (i64::from(shard.h0) + hour as i64) * 3600,
                i32::from(cell.z_cell),
                i64::from(cell.regime),
            ))
        });
        let (ground, roads, t, z_cell, regime) = point.unwrap_or_else(|| {
            (
                vec![0; crate::snow::GROUND_OUT],
                vec![vec![0; 8]; snowpack::ROADS],
                0,
                0,
                0,
            )
        });
        let parts = Parts {
            ground,
            roads,
            bands: Vec::new(),
            lake: Vec::new(),
        };
        let state = present::encode(
            parts,
            Output {
                lat,
                lon,
                z_site,
                z_cell,
                regime,
                t,
                src: "pack",
                winter: true,
                look,
                prev_banks: None,
            },
        )?;
        Ok(Reading { state, pending })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn planet_edges() {
        assert_eq!(cell_of(-90., 180.), (0, 719));
        assert_eq!(cell_of(90., -180.), (0, 0));
        assert_eq!(cell_of(0., -180.1), (1439, 360));
    }
    #[test]
    fn local_point_survives_source_removal_and_expires_without_repinning() {
        let (s, file, r, manifest, index) = snowpack::sample_build(1, 1).unwrap();
        let now = f64::from(s.h0) * 3600.;
        let root = std::env::temp_dir().join(format!("bne-pack-point-{}", std::process::id()));
        let entry = snowpack::parse_index(&index).unwrap().remove(0);
        let dir = root.join(&entry.build);
        let path = dir.join(r.x.to_string()).join(format!("{}.bsp", r.y));
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(root.join("index.json"), index).unwrap();
        fs::write(dir.join("manifest.json"), manifest).unwrap();
        fs::write(&path, &file).unwrap();
        let pack = Pack::local(&root, now).unwrap();
        let c = &s.cells[0];
        let lat = 90. - (f64::from(c.cj) + 0.5) / 4.;
        let lon = (f64::from(c.ci) + 0.5) / 4. - 180.;
        let read = |at| pack.get(lat, lon, 10, at, true).unwrap();
        let first = read(now);
        assert!(!first.pending);
        assert_eq!(first.state.message["t"], now as i64);
        assert!(first.state.look.is_some());
        assert_eq!(pack.cache().decoded_bytes(), s.decoded_bytes());
        let cold = Pack::local(&root, now).unwrap();
        fs::write(&path, vec![0; file.len()]).unwrap();
        let missing = cold.get(lat, lon, 10, now, false).unwrap();
        assert!(missing.pending);
        assert!(missing.state.look.is_none());
        assert_eq!(missing.state.message["t"], 0);
        cold.cache().fail_shard((r.x, r.y));
        assert!(!cold.get(lat, lon, 10, now, false).unwrap().pending);
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(first.state.message, read(now).state.message);
        let expired = read(now + 3600. * (f64::from(s.hours) + 24.));
        assert_eq!(expired.state.message["t"], 0);
        assert!(!expired.pending);
    }
}
