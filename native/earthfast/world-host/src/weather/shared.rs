//! Shared winter for hourly forecasts and pinned packs. Workers extract the numbers from
//! the kernel once. The host applies hysteresis only after it accepts a job.
use super::{
    derive::{distance_m, Point},
    present,
};
use crate::{
    snow::{self, CLASSES},
    snowroad,
};
use serde_json::{json, Value};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct View {
    pub cover: i64,
    pub depth: i64,
}

impl View {
    pub fn message(self) -> Value {
        json!({"type":"snow","snow":{"mode":"real","cover":self.cover,"depth":self.depth}})
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Changes {
    pub changed: bool,
    pub textures_changed: bool,
    pub roads_changed: bool,
    pub broadcast: Option<View>,
}

#[derive(Debug)]
struct Roads {
    banks: [i64; CLASSES],
    bare: bool,
}

impl Roads {
    fn new(look: &snowroad::Look) -> Self {
        // Snow-free skins share the same key as winter off. Even with no
        // banks, covered paint, decks or walks still require a winter key.
        let bare = look.bank_bin.iter().all(|&v| v <= 0)
            && look.marking.iter().all(|&v| v >= 1000)
            && look.deck_cover.iter().all(|&v| v <= 0)
            && look
                .walks
                .iter()
                .all(|&[state, cover]| state == snowroad::W_CLEAR && cover <= 0);
        Self {
            banks: look.bank_bin,
            bare,
        }
    }
}

#[derive(Debug)]
pub struct Commit {
    site: Point,
    relief: Option<i64>,
    z_cell: i32,
    view: View,
    bands: Option<Box<[[i64; 4]; 8]>>,
    ice_mm: i64,
    shares: Vec<i64>,
    roads: Option<Roads>,
}

impl Commit {
    /// Point replay has its own spatial field. Never synthesize a uniform
    /// height table or use another driver's road bins for these readings.
    fn pack(state: &present::State, site: Point) -> Result<Self, &'static str> {
        let g = &state.parts.ground;
        if g.len() != snow::GROUND_OUT || !state.parts.bands.is_empty() {
            return Err("snow: invalid pack reading");
        }
        Ok(Self {
            site,
            view: View {
                cover: g[9],
                depth: g[8],
            },
            roads: state.look.as_ref().map(Roads::new),
            bands: None,
            relief: None,
            z_cell: 0,
            ice_mm: 0,
            shares: Vec::new(),
        })
    }
    pub(super) fn for_provider(
        state: &present::State,
        site: Point,
        top: Option<i64>,
        pack: bool,
    ) -> Result<Self, &'static str> {
        if pack {
            Self::pack(state, site)
        } else {
            Self::new(state, site, top)
        }
    }

    pub fn new(
        state: &present::State,
        site: Point,
        relief: Option<i64>,
    ) -> Result<Self, &'static str> {
        let p = &state.parts;
        if !p.valid() || p.bands.len() != snow::BAND_DZ.len() || p.roads.len() < CLASSES {
            return Err("snow: incomplete winter state");
        }
        let z_cell = i32::try_from(p.bands[2][0]).map_err(|_| "snow: invalid cell height")?;
        let mut bands = Box::new([[0; 4]; 8]);
        for ((band, row), dz) in bands.iter_mut().zip(&p.bands).zip(snow::BAND_DZ) {
            if z_cell.checked_add(dz).map(i64::from) != Some(row[0]) {
                return Err("snow: invalid band height");
            }
            band.copy_from_slice(&row[1..5]);
        }
        if relief.is_some_and(|m| m.checked_add(snow::RELIEF_MARGIN_M).is_none()) {
            return Err("snow: invalid cell relief");
        }
        let shares = if let Some(look) = &state.look {
            // Road masks number the five classes within each zone.
            (0..snowroad::SLOTS)
                .map(|i| look.shares[i % CLASSES][i / CLASSES])
                .collect()
        } else {
            p.roads[..CLASSES]
                .iter()
                .map(|row| {
                    u8::try_from(row[0])
                        .map(snow::road_share)
                        .map_err(|_| "snow: invalid road condition")
                })
                .collect::<Result<_, _>>()?
        };
        Ok(Self {
            site,
            relief,
            z_cell,
            view: View {
                cover: p.ground[9],
                depth: p.ground[8],
            },
            bands: Some(bands),
            ice_mm: p.lake.get(1).copied().unwrap_or_default(),
            shares,
            roads: state.look.as_ref().map(Roads::new),
        })
    }
}

#[derive(Debug, PartialEq, Eq)]
struct Table {
    rows: Vec<[i64; 4]>,
    shares: Vec<i64>,
    ice: i64,
}

impl Table {
    fn drawn(&self) -> bool {
        self.ice > 0 || self.rows.iter().any(|r| r[1] > 0)
    }
}

#[derive(Debug)]
pub struct Shared {
    cover: bool,
    table: Option<Table>,
    bins: [i64; 8],
    banks: [i64; CLASSES],
    skin: Option<[i64; CLASSES]>,
    view: Option<View>,
    site: Option<Point>,
}

impl Default for Shared {
    fn default() -> Self {
        Self::new(true)
    }
}

impl Shared {
    pub fn new(cover: bool) -> Self {
        Self {
            cover,
            table: None,
            bins: [-1; 8],
            banks: [-1; CLASSES],
            skin: None,
            view: None,
            site: None,
        }
    }

    pub fn banks(&self) -> [i64; CLASSES] {
        self.banks
    }
    pub fn bins(&self) -> [i64; 8] {
        self.bins
    }
    pub fn skin(&self) -> Option<[i64; CLASSES]> {
        self.skin
    }
    pub fn site(&self) -> Option<Point> {
        self.site
    }
    pub fn view(&self) -> Option<View> {
        self.view
    }
    pub fn rows(&self) -> Option<&[[i64; 4]]> {
        self.table.as_ref().map(|t| t.rows.as_slice())
    }
    pub fn shares(&self) -> Option<&[i64]> {
        self.table.as_ref().map(|t| t.shares.as_slice())
    }
    pub fn ice(&self) -> i64 {
        self.table.as_ref().map_or(-1, |t| t.ice)
    }

    pub fn commit(&mut self, record: Commit) -> Changes {
        let mut changes = Changes::default();
        if let Some(roads) = record.roads {
            self.banks = roads.banks;
            let skin = (!roads.bare).then_some(roads.banks);
            changes.roads_changed = self.skin != skin;
            self.skin = skin;
        }
        if !self.cover {
            return changes;
        }
        let Some(bands) = record.bands else {
            changes.changed = self.view != Some(record.view);
            changes.broadcast = changes.changed.then_some(record.view);
            self.view = Some(record.view);
            self.site = Some(record.site);
            return changes;
        };
        let (rows, bins) = if let Some(top) = record.relief {
            snow::band_table_relief(&bands, record.z_cell, &self.bins, top)
        } else {
            let full = snow::band_table(&bands, record.z_cell, &self.bins);
            (full.to_vec(), full.map(|row| row[2]))
        };
        let table = Table {
            rows,
            shares: record.shares,
            ice: snow::lake_share(record.ice_mm, self.ice()),
        };
        // A dry table still updates the replay view and location. Texture
        // work is needed only if snow or ice was visible or becomes visible.
        changes.changed = self.table.as_ref() != Some(&table);
        changes.textures_changed =
            changes.changed && (table.drawn() || self.table.as_ref().is_some_and(Table::drawn));
        changes.broadcast = changes.changed.then_some(record.view);
        self.table = Some(table);
        self.bins = bins;
        self.view = Some(record.view);
        self.site = Some(record.site);
        changes
    }

    /// Call only for a first pose or teleport. Another driver may already
    /// have populated the destination, so compare with the shared site.
    pub fn leave(&mut self, site: Point) -> Changes {
        if self.table.is_none() && self.skin.is_none() && self.view.is_none() {
            self.site = None;
            return Changes::default();
        }
        if self
            .site
            .is_some_and(|old| distance_m(old, site) <= 50_000.)
        {
            return Changes::default();
        }
        let drawn = self
            .table
            .as_ref()
            .map_or_else(|| self.view.is_some_and(|v| v.cover > 0), Table::drawn);
        let roads = self.skin.is_some();
        *self = Self::new(self.cover);
        Changes {
            changed: true,
            textures_changed: drawn,
            roads_changed: roads,
            broadcast: drawn.then_some(View::default()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HERE: Point = (41., 12.);
    const FAR: Point = (42., 12.);

    #[test]
    fn pack_broadcasts_changes_without_uniform_texture_tables() {
        let mut s = Shared::default();
        let mut state = dry();
        assert!(Commit::pack(&state, HERE).is_err());
        state.parts.bands.clear();
        state.parts.ground[9] = 4;
        let commit = |state: &present::State, site| Commit::pack(state, site).unwrap();
        let update = s.commit(commit(&state, HERE));
        assert_eq!(update.broadcast, Some(View { cover: 4, depth: 0 }));
        assert!(!update.textures_changed);
        assert!(s.rows().is_none());
        assert_eq!(s.ice(), -1);
        assert_eq!(s.commit(commit(&state, FAR)), Changes::default());
        assert_eq!(s.site(), Some(FAR));
        assert_eq!(s.leave(FAR), Changes::default());
        assert_eq!(s.leave(HERE).broadcast, Some(View::default()));
        state.parts.ground[9] = 0;
        assert_eq!(
            s.commit(commit(&state, HERE)).broadcast,
            Some(View::default())
        );
        assert_eq!(s.leave(FAR).broadcast, None);
        let mut disabled = Shared::new(false);
        assert_eq!(disabled.commit(commit(&state, HERE)), Changes::default());
        assert_eq!(disabled.view(), None);
    }

    fn dry() -> present::State {
        let mut state = present::preset_message("heavy", HERE.0, HERE.1, -1, None, false).unwrap();
        state.message = Value::Null;
        state.parts.ground.fill(0);
        for row in &mut state.parts.bands {
            row[1..].fill(0);
        }
        for row in &mut state.parts.roads {
            row.fill(0);
        }
        state.parts.lake.fill(0);
        state
    }

    fn apply(shared: &mut Shared, state: &present::State) -> Changes {
        shared.commit(Commit::new(state, HERE, None).unwrap())
    }

    #[test]
    fn dry_table_replays_latest_view_and_moves_without_redraw() {
        let mut shared = Shared::default();
        let mut state = dry();
        assert_eq!(
            apply(&mut shared, &state),
            Changes {
                changed: true,
                broadcast: Some(View::default()),
                ..Changes::default()
            }
        );
        assert_eq!(shared.shares().unwrap(), &[0; CLASSES]);
        state.parts.ground[8] = 1;
        let moved = Commit::new(&state, FAR, None).unwrap();
        assert_eq!(shared.commit(moved), Changes::default());
        assert_eq!(shared.view().unwrap().depth, 1);
        assert_eq!(shared.site(), Some(FAR));
        assert_eq!(shared.leave((42.1, 12.)), Changes::default());
        assert_eq!(
            shared.leave(HERE),
            Changes {
                changed: true,
                ..Changes::default()
            }
        );
        assert_eq!(shared.leave(HERE), Changes::default());
        assert!(shared.view().is_none() && shared.rows().is_none());
    }

    #[test]
    fn lake_ice_alone_redraws_and_broadcasts_zero_cover_on_departure() {
        let mut shared = Shared::default();
        let mut state = dry();
        state.parts.lake[1] = 1000;
        assert!(apply(&mut shared, &state).textures_changed);
        assert!(shared.ice() > 0);
        assert_eq!(apply(&mut shared, &state), Changes::default());
        let changes = shared.leave(FAR);
        assert!(changes.changed && changes.textures_changed);
        assert_eq!(
            changes.broadcast.unwrap().message(),
            json!({"type":"snow","snow":{"mode":"real","cover":0,"depth":0}})
        );
        assert_eq!(shared.ice(), -1);
        assert_eq!(shared.bins(), [-1; 8]);
    }

    #[test]
    fn relief_keeps_high_bins_and_masks_are_zone_major() {
        let mut shared = Shared::default();
        let mut state = dry();
        state.parts.bands[7][1..3].fill(3000);
        let mut look = snowroad::Look::default();
        for (c, row) in look.shares.iter_mut().enumerate() {
            *row = [c as i64, c as i64 + 1, c as i64 + 2];
        }
        state.look = Some(look);
        let z = state.parts.bands[2][0];
        let clipped = Commit::new(&state, HERE, Some(z)).unwrap();
        assert!(!shared.commit(clipped).textures_changed);
        assert_eq!(
            shared.rows().unwrap().last().unwrap()[0],
            z + snow::RELIEF_MARGIN_M
        );
        assert!(shared.bins()[7] > 0);
        assert_eq!(
            shared.shares().unwrap(),
            &[0, 1, 2, 3, 4, 1, 2, 3, 4, 5, 2, 3, 4, 5, 6]
        );
        assert!(apply(&mut shared, &state).textures_changed);
        assert_eq!(shared.rows().unwrap().len(), 8);
    }

    #[test]
    fn road_skins_change_independently_of_cover_and_retain_hysteresis() {
        let mut shared = Shared::new(false);
        let mut state = dry();
        let mut look = snowroad::Look::default();
        look.marking.fill(1000);
        look.walks.fill([snowroad::W_CLEAR, 0]);
        state.look = Some(look);
        assert_eq!(apply(&mut shared, &state), Changes::default());
        assert_eq!(shared.banks(), [0; CLASSES]);
        assert!(shared.skin().is_none());
        state.look.as_mut().unwrap().marking[0] = 900;
        assert_eq!(
            apply(&mut shared, &state),
            Changes {
                roads_changed: true,
                ..Changes::default()
            }
        );
        assert_eq!(shared.skin(), Some([0; CLASSES]));
        assert_eq!(apply(&mut shared, &state), Changes::default());
        state.look.as_mut().unwrap().bank_bin[2] = 2;
        assert!(apply(&mut shared, &state).roads_changed);
        state.look = None;
        assert_eq!(apply(&mut shared, &state), Changes::default());
        assert_eq!(shared.banks()[2], 2);
        assert!(shared.site().is_none() && shared.view().is_none());
        assert_eq!(
            shared.leave(FAR),
            Changes {
                changed: true,
                roads_changed: true,
                ..Changes::default()
            }
        );
        assert_eq!(shared.banks(), [-1; CLASSES]);
        assert_eq!(apply(&mut shared, &state), Changes::default());
    }

    #[test]
    fn incomplete_and_malformed_states_are_rejected() {
        let mut state = dry();
        assert!(Commit::new(&state, HERE, Some(i64::MAX)).is_err());
        state.parts.bands[1][0] += 1;
        assert!(Commit::new(&state, HERE, None).is_err());
        state.parts.wet_only();
        assert!(Commit::new(&state, HERE, None).is_err());
    }
}
