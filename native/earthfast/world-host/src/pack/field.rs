//! Snapshot of local v1 spatial tables. Clone a cheap snapshot for the
//! worker. Only the owner publishes a stage and invalidates changed cells.
use super::{cell_of, Pack};
use crate::snowpack::{shard_of, CELLS_X, CELLS_Y};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    sync::Arc,
};

type Key = (u16, u16);
type Hour = Option<usize>;
type Want = (Key, Hour);
pub type Tables = BTreeMap<Key, Vec<[i64; 6]>>;
type Update = (Key, Option<Arc<Tables>>);
pub(super) const VISIBLE: usize = 128;
const RETRY_S: f64 = 30.;
const NEAR_KM: f64 = 90.;
const FAR_KM: f64 = 450.;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Ring {
    Near,
    Far,
}

struct Refresh {
    ring: Ring,
    want: Want,
    covered: BTreeSet<Key>,
}

#[must_use]
pub struct Stage {
    hour: Hour,
    tables: Vec<Update>,
    refresh: Option<Refresh>,
}

#[derive(Clone, Default)]
pub struct Field {
    visible: BTreeMap<Key, (usize, Arc<Tables>)>,
    order: VecDeque<Key>,
    refreshed: [Option<(Want, f64)>; 2],
}

impl Pack {
    /// None means retry later. An absent or permanently failed shard is a
    /// known empty table, so a ring containing it can settle.
    pub fn tables(&self, key: Key, hour: usize) -> Option<Tables> {
        let Some(shard) = self.shard(key) else {
            return (self.pin().reference(key).is_none() || !self.cache().retryable(key))
                .then(Tables::new);
        };
        Some(
            std::panic::catch_unwind(|| {
                shard
                    .cells
                    .iter()
                    .filter_map(|c| c.look(hour).map(|rows| ((c.ci, c.cj), rows)))
                    .collect()
            })
            .unwrap_or_else(|_| {
                self.cache().fail_shard(key);
                Tables::new()
            }),
        )
    }

    pub fn pin_home(&self, lat: f64, lon: f64) {
        let (ci, cj) = cell_of(lat, lon);
        self.cache().pin_home(shard_of(ci, cj));
    }
}

impl Field {
    pub fn table(&self, ci: i32, cj: i32) -> Option<&[[i64; 6]]> {
        if !(0..i32::from(CELLS_Y)).contains(&cj) {
            return None;
        }
        let cell = (ci.rem_euclid(i32::from(CELLS_X)) as u16, cj as u16);
        self.visible
            .get(&shard_of(cell.0, cell.1))?
            .1
            .get(&cell)
            .map(Vec::as_slice)
    }

    pub fn visible(&self) -> impl Iterator<Item = (Key, usize)> + '_ {
        self.order.iter().map(|k| (*k, self.visible[k].0))
    }

    fn fresh(&self, ring: Ring, want: Want, tick: f64) -> bool {
        self.refreshed[ring as usize].is_some_and(|(old, retry)| old == want && tick < retry)
    }

    pub fn due(&self, lat: f64, lon: f64, hour: Hour, tick: f64) -> bool {
        let want = (cell_of(lat, lon), hour);
        [Ring::Near, Ring::Far]
            .into_iter()
            .any(|r| !self.fresh(r, want, tick))
    }

    pub fn anchor(
        &self,
        lat: f64,
        lon: f64,
        hour: Hour,
        mut read: impl FnMut(Key, usize) -> Option<Tables>,
    ) -> Stage {
        let (ci, cj) = cell_of(lat, lon);
        let key = shard_of(ci, cj);
        let mut tables = Vec::new();
        if let Some(h) = hour {
            if self.visible.get(&key).is_none_or(|(old, _)| *old != h) {
                tables.push((key, read(key, h).map(Arc::new)));
            }
        }
        Stage {
            hour,
            tables,
            refresh: None,
        }
    }

    /// The caller supplies the pinned inventory. Prune out-of-range
    /// candidates before selection and sort at most VISIBLE entries.
    #[allow(clippy::too_many_arguments)]
    pub fn update(
        &self,
        lat: f64,
        lon: f64,
        hour: Hour,
        ring: Ring,
        tick: f64,
        keys: impl Iterator<Item = Key>,
        mut read: impl FnMut(Key, usize) -> Option<Tables>,
    ) -> Option<Stage> {
        let cell = cell_of(lat, lon);
        let want = (cell, hour);
        let mut stage = Stage {
            hour,
            tables: Vec::new(),
            refresh: Some(Refresh {
                ring,
                want,
                covered: BTreeSet::new(),
            }),
        };
        let Some(h) = hour else { return Some(stage) };
        if self.fresh(ring, want, tick) {
            return None;
        }
        let home = shard_of(cell.0, cell.1);
        let scale = 111.2 * libm::cos(lat.to_radians());
        let mut candidates: Vec<_> = keys
            .filter_map(|key| {
                let (x, y) = key;
                let dy = (lat - (88. - 4. * f64::from(y))).abs();
                let ey = (dy - 2.).max(0.) * 111.2;
                if ey > FAR_KM {
                    return None;
                }
                let dx = ((lon - (-178. + 4. * f64::from(x)) + 180.).rem_euclid(360.) - 180.).abs();
                let edge = libm::hypot(ey, (dx - 2.).max(0.) * scale);
                (edge <= FAR_KM)
                    .then(|| (key != home, edge, libm::hypot(dy * 111.2, dx * scale), key))
            })
            .collect();
        let cmp = |a: &(bool, f64, f64, Key), b: &(bool, f64, f64, Key)| {
            a.0.cmp(&b.0)
                .then_with(|| a.1.total_cmp(&b.1))
                .then_with(|| a.2.total_cmp(&b.2))
                .then_with(|| a.3.cmp(&b.3))
        };
        if candidates.len() > VISIBLE {
            candidates.select_nth_unstable_by(VISIBLE, cmp);
            candidates.truncate(VISIBLE);
        }
        candidates.sort_unstable_by(cmp);
        let refresh = stage.refresh.as_mut().unwrap();
        for (_, edge, _, key) in candidates {
            refresh.covered.insert(key);
            if (edge <= NEAR_KM) == (ring == Ring::Near) {
                let tables = match self.visible.get(&key) {
                    Some((prev, value)) if *prev == h => Some(value.clone()),
                    _ => read(key, h).map(Arc::new),
                };
                stage.tables.push((key, tables));
            }
        }
        Some(stage)
    }

    pub fn publish(&mut self, stage: Stage, hour: Hour, tick: f64) -> Vec<(i32, i32)> {
        if stage.hour != hour {
            return Vec::new();
        }
        let covered = stage.refresh.map(|r| {
            let retry = if stage.tables.iter().all(|(_, t)| t.is_some()) {
                f64::INFINITY
            } else {
                tick + RETRY_S
            };
            self.refreshed[r.ring as usize] = Some((r.want, retry));
            r.covered
        });
        // Snapshot only shard references. Unchanged tables are shared, so
        // invalidation never needs to flatten or clone the world's cells.
        let old = self.visible.clone();
        self.visible.retain(|key, (h, _)| {
            hour.is_some_and(|now| *h == now || covered.as_ref().is_none_or(|c| c.contains(key)))
        });
        self.order.retain(|key| self.visible.contains_key(key));
        if let Some(h) = hour {
            for (key, tables) in stage.tables {
                if let Some(t) = tables {
                    if self.visible.insert(key, (h, t)).is_some() {
                        self.order.retain(|k| *k != key);
                    }
                    self.order.push_back(key);
                }
            }
        }
        while self.order.len() > VISIBLE {
            self.visible.remove(&self.order.pop_front().unwrap());
        }
        let mut changed = Vec::new();
        for (key, (_, before)) in &old {
            if let Some((_, after)) = self.visible.get(key) {
                if Arc::ptr_eq(before, after) {
                    continue;
                }
                changed.extend(
                    before
                        .iter()
                        .filter(|(k, v)| after.get(k) != Some(v))
                        .map(|(k, _)| *k),
                );
                changed.extend(after.keys().filter(|k| !before.contains_key(k)).copied());
            } else {
                changed.extend(before.keys().copied());
            }
        }
        for (key, (_, after)) in &self.visible {
            if !old.contains_key(key) {
                changed.extend(after.keys().copied());
            }
        }
        changed.sort_unstable();
        let cols = i32::from(CELLS_X);
        let mut out: Vec<_> = changed
            .iter()
            .map(|&(x, y)| (i32::from(x), i32::from(y)))
            .collect();
        for i in 0..out.len() {
            let (x, y) = out[i];
            if x < 2 || x >= cols - 2 {
                out.push((if x < 2 { x + cols } else { x - cols }, y));
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn west(_: Key, h: usize) -> Option<Tables> {
        Some(
            [((0, 360), vec![[0, 8, h as i64, 1, 2, 0]])]
                .into_iter()
                .collect(),
        )
    }

    #[test]
    fn stage_has_no_effect_until_published_and_old_hours_are_rejected() {
        let mut f = Field::default();
        let stage = f.anchor(0., 180., Some(0), west);
        assert_eq!(f.table(0, 360), None);
        assert!(f.publish(stage, Some(1), 0.).is_empty());
        assert_eq!(f.table(0, 360), None);
        let stage = f.anchor(0., 180., Some(1), west);
        assert_eq!(f.publish(stage, Some(1), 0.), [(0, 360), (1440, 360)]);
        let snapshot = f.clone();
        let stage = f.anchor(0., 180., Some(1), |_, _| panic!("already staged"));
        assert!(f.publish(stage, Some(1), 0.).is_empty());
        let stage = f.anchor(0., 180., None, |_, _| panic!("expired"));
        assert_eq!(f.publish(stage, None, 0.), [(0, 360), (1440, 360)]);
        assert_eq!(f.table(0, 360), None);
        assert_eq!(snapshot.table(1440, 360).unwrap()[0][2], 1);
        assert!(snapshot.table(0, -1).is_none());
    }

    #[test]
    fn retry_retains_covered_tables_only_and_replaces_them_at_deadline() {
        let mut f = Field::default();
        let first = f.anchor(0., -180., Some(0), west);
        f.publish(first, Some(0), 0.);
        let keys = [(0, 22), (89, 22)];
        let update = |f: &Field, tick, ring| {
            f.update(
                0.,
                -180.,
                Some(1),
                ring,
                tick,
                keys.into_iter(),
                |k, h| match k {
                    (0, 22) if tick < 31. => None,
                    (0, 22) => west(k, h),
                    _ => Some(Tables::new()),
                },
            )
        };
        for ring in [Ring::Near, Ring::Far] {
            let stage = update(&f, 1., ring).unwrap();
            assert!(f.publish(stage, Some(1), 1.).is_empty());
        }
        assert!(!f.due(0., -180., Some(1), 30.999));
        assert_eq!(f.table(0, 360).unwrap()[0][2], 0);
        assert!(update(&f, 30.999, Ring::Near).is_none());
        assert!(f.due(0., -180., Some(1), 31.));
        let stage = update(&f, 31., Ring::Near).unwrap();
        assert_eq!(f.publish(stage, Some(1), 31.), [(0, 360), (1440, 360)]);
        assert_eq!(f.table(0, 360).unwrap()[0][2], 1);
        assert!(!f.due(0., -180., Some(1), 32.));
    }

    #[test]
    fn cap_across_teleports_includes_known_empty_shards() {
        let mut field = Field::default();
        for i in 0..=VISIBLE {
            let stage = field.anchor(
                88. - 4. * (i / 90) as f64,
                -178. + 4. * (i % 90) as f64,
                Some(0),
                |_, _| Some(Tables::new()),
            );
            field.publish(stage, Some(0), 0.);
        }
        assert_eq!(field.visible().count(), VISIBLE);
        assert_eq!(field.visible().next(), Some(((1, 0), 0)));
        assert_eq!(field.visible().last(), Some(((38, 1), 0)));
    }
}
