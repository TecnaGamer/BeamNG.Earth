//! Resolve the process-wide memory policy from the final server environment.
//! The caller supplies installed or container-limited RAM once. No system
//! probes, writes or imports of the worker modules are needed.
use super::{gb_to_mb, profile, ram_limit_mb, ram_tier};
use crate::server_flags::{lexical::numeric, paths::space};

#[derive(Debug)]
pub struct Settings {
    pub setting_gb: f64,
    pub tasks_per_child: i64,
    forced: Option<&'static str>,
    lean: bool,
    tree: bool,
    packed: bool,
    shed: Option<i64>,
    rotate: Option<i64>,
    tree_mb: Option<i64>,
    low_free: Option<f64>,
    dem: Option<i64>,
    map: Option<i64>,
}

#[derive(Debug, PartialEq)]
pub struct Budget {
    pub tier: &'static str,
    /// Selects the CPU share independently of the player's RAM limit.
    pub small_machine: bool,
    pub limit_mb: f64,
    pub shed_mb: i64,
    pub rotate_mb: i64,
    pub low_free_gb: f64,
    pub tree_mb: f64,
    pub caches: CacheSizes,
}

/// Per-process capacities. Bytes and item counts have explicit units. The
/// host may supply smaller starting caches instead of the module defaults.
#[derive(Debug, PartialEq)]
pub struct CacheSizes {
    pub dem_tiles: i64,
    pub map_mb: i64,
    pub wall_cells: i64,
    pub facts: i64,
    pub finished_mb: i64,
    pub decoded: i64,
    pub image_tiles: i64,
    pub pmtiles_mb: i64,
    pub range_bytes: i64,
    pub sea_cells: i64,
    /// Radius multiplier and maximum texture dimension on small profiles.
    pub far: Option<(f64, i64)>,
}

impl Default for CacheSizes {
    fn default() -> Self {
        Self {
            dem_tiles: 512,
            map_mb: 256,
            wall_cells: 48,
            facts: 640,
            finished_mb: 160,
            decoded: 384,
            image_tiles: 512,
            pmtiles_mb: 96,
            range_bytes: 64 << 20,
            sea_cells: 24,
            far: None,
        }
    }
}

fn decimal(text: &str) -> Option<f64> {
    numeric(text.trim_matches(space))?.parse().ok()
}

impl Settings {
    /// Return the name of a malformed strict worker override. The Max RAM,
    /// tasks-per-child and map cache settings have their own fallback rules.
    pub fn read<'a>(get: impl Fn(&str) -> Option<&'a str>) -> Result<Self, &'static str> {
        let value = |k: &str| get(k).unwrap_or_default();
        let integer = |key: &'static str| {
            get(key)
                .filter(|v| !v.is_empty())
                .map(|v| numeric(v).and_then(|s| s.parse::<i64>().ok()).ok_or(key))
                .transpose()
        };
        let setting_gb = decimal(value("BNGE_MAX_RAM_GB"))
            .filter(|&n| n > 0. && n < 1e6)
            .unwrap_or_default();
        let forced = match value("BNGE_BUDGET").to_ascii_lowercase().as_str() {
            "desktop" => Some("desktop"),
            "small" => Some("small"),
            "lean" => Some("lean"),
            "emergency" => Some("emergency"),
            _ => None,
        };
        let low_free = get("BNGE_LOW_FREE_GB")
            .filter(|v| !v.is_empty())
            .map(|v| decimal(v).ok_or("BNGE_LOW_FREE_GB"))
            .transpose()?;
        Ok(Self {
            setting_gb,
            forced,
            lean: !matches!(
                value("BNGE_LEAN").to_ascii_lowercase().as_str(),
                "off" | "0" | "false" | "no"
            ),
            tree: matches!(
                value("BNGE_TREE").to_ascii_lowercase().as_str(),
                "on" | "1" | "true"
            ),
            packed: value("BNGE_DEM_MIRROR_ZSTD") != "0",
            shed: integer("BNGE_SHED_MB")?,
            rotate: integer("BNGE_ROTATE_MB")?,
            tree_mb: integer("BNGE_TREE_MB")?,
            low_free,
            dem: integer("BNGE_DEM_MEM_TILES")?,
            map: integer("BNGE_MAPDATA_MB").ok().flatten().filter(|&n| n > 0),
            tasks_per_child: integer("BNGE_TASKS_PER_CHILD")
                .ok()
                .flatten()
                .unwrap_or(40)
                .max(0),
        })
    }

    /// Physical RAM is in decimal GB. The player's limit is in GiB and the
    /// resulting budget uses MiB, matching the existing server and workers.
    pub fn resolve(&self, gb: Option<f64>, mut caches: CacheSizes) -> Result<Budget, &'static str> {
        let gb = gb.filter(|g| g.is_finite() && *g > 0.);
        let total = gb.map(gb_to_mb).unwrap_or_default();
        let limit = if total == 0. && self.setting_gb == 0. {
            0.
        } else {
            ram_limit_mb(self.setting_gb, total)
        };
        let small_machine = self
            .forced
            .map_or_else(|| gb.is_some_and(|n| n < 20.), |tier| tier != "desktop");
        let tier = match self.forced {
            Some("emergency" | "lean") if !self.lean => "small",
            Some(tier) => tier,
            None if limit == 0. => "desktop",
            None => match ram_tier(limit) {
                "emergency" | "lean" if !self.lean => "small",
                tier => tier,
            },
        };
        let small = tier != "desktop";
        let (shed, rotate) = profile::ceilings(small, gb, Some(tier), limit);
        if small {
            let sizes = profile::small_caches(gb, tier);
            caches.dem_tiles = sizes.dem;
            caches.map_mb = sizes.data;
            caches.wall_cells = sizes.walls;
            caches.facts = sizes.facts;
            caches.far = Some(sizes.far);
            (caches.finished_mb, caches.decoded) =
                profile::imagery(gb, sizes.lean, caches.finished_mb, caches.decoded)?;
            if sizes.lean {
                (
                    caches.image_tiles,
                    caches.pmtiles_mb,
                    caches.range_bytes,
                    caches.sea_cells,
                ) = profile::lean_caches(
                    caches.image_tiles,
                    caches.pmtiles_mb,
                    caches.range_bytes,
                    caches.sea_cells,
                );
            }
        } else {
            let (tiles, map) = profile::desktop_caches(limit, caches.dem_tiles, self.packed, 256);
            caches.dem_tiles = tiles;
            caches.map_mb = map.unwrap_or(caches.map_mb);
        }
        caches.dem_tiles = self.dem.unwrap_or(caches.dem_tiles);
        caches.map_mb = self.map.unwrap_or(caches.map_mb);
        Ok(Budget {
            tier,
            small_machine,
            limit_mb: limit,
            shed_mb: self.shed.unwrap_or(shed),
            rotate_mb: self.rotate.unwrap_or(rotate),
            low_free_gb: self.low_free.unwrap_or_else(|| profile::low_free_gb(gb)),
            tree_mb: self.tree_mb.map_or_else(
                || if self.tree { profile::tree_mb(gb) } else { 0. },
                |n| n as f64,
            ),
            caches,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn settings(vars: &[(&str, &str)]) -> Settings {
        Settings::read(|key| vars.iter().find(|(k, _)| *k == key).map(|(_, v)| *v)).unwrap()
    }

    #[test]
    fn installed_ram_controls_cpu_share_while_limit_controls_caches() {
        let small = settings(&[("BNGE_MAX_RAM_GB", "2")])
            .resolve(Some(32.), CacheSizes::default())
            .unwrap();
        assert_eq!(small.tier, "lean");
        assert!(!small.small_machine);
        assert_eq!(small.limit_mb, 2048.);
        assert_eq!(small.caches.range_bytes, 16 << 20);
        assert_eq!(small.caches.pmtiles_mb, 32);
        assert_eq!(small.caches.far, Some((0.6, 256)));
        let large = settings(&[("BNGE_MAX_RAM_GB", "10")])
            .resolve(Some(16.), CacheSizes::default())
            .unwrap();
        assert_eq!(large.tier, "desktop");
        assert!(large.small_machine);
        assert_eq!(large.caches.dem_tiles, 256);
        assert_eq!(large.caches.map_mb, 384);
        assert_eq!(large.caches.far, None);
    }

    #[test]
    fn known_and_unknown_ram_use_distinct_ceiling_rules() {
        let auto = settings(&[]);
        let unknown = auto.resolve(None, CacheSizes::default()).unwrap();
        assert_eq!(unknown.limit_mb, 0.);
        assert_eq!((unknown.shed_mb, unknown.rotate_mb), (0, 0));
        assert_eq!(unknown.caches.map_mb, 256);
        for (gb, tier, data) in [
            (5.5, "emergency", 96),
            (8., "lean", 128),
            (13., "small", 160),
            (14., "small", 384),
            (20., "desktop", 384),
        ] {
            let current = auto.resolve(Some(gb), CacheSizes::default()).unwrap();
            assert_eq!((current.tier, current.caches.map_mb), (tier, data));
            assert!(current.rotate_mb > current.shed_mb);
        }
    }

    #[test]
    fn explicit_overrides_win_and_disabled_lean_uses_small_profile() {
        let options = settings(&[
            ("BNGE_BUDGET", "EMERGENCY"),
            ("BNGE_LEAN", "no"),
            ("BNGE_ROTATE_MB", "0"),
            ("BNGE_DEM_MEM_TILES", "17"),
            ("BNGE_MAPDATA_MB", "bad"),
            ("BNGE_SHED_MB", "2_000"),
            ("BNGE_LOW_FREE_GB", "0.25"),
            ("BNGE_TREE_MB", "99"),
            ("BNGE_TASKS_PER_CHILD", "-3"),
        ]);
        let p = options.resolve(Some(32.), CacheSizes::default()).unwrap();
        assert_eq!(p.tier, "small");
        assert!(p.small_machine);
        assert_eq!((p.caches.dem_tiles, p.caches.map_mb), (17, 384));
        assert_eq!(
            (p.shed_mb, p.rotate_mb, p.tree_mb, p.low_free_gb),
            (2000, 0, 99., 0.25)
        );
        assert_eq!(options.tasks_per_child, 0);
        assert_eq!(
            Settings::read(|k| (k == "BNGE_SHED_MB").then_some("malformed")).unwrap_err(),
            "BNGE_SHED_MB"
        );
    }

    #[test]
    fn do_not_expand_previously_reduced_imagery_or_tile_caches() {
        let start = CacheSizes {
            image_tiles: 32,
            decoded: 15,
            finished_mb: 8,
            sea_cells: 2,
            ..Default::default()
        };
        let p = settings(&[]).resolve(Some(4.), start).unwrap();
        assert_eq!(
            (
                p.caches.image_tiles,
                p.caches.decoded,
                p.caches.finished_mb,
                p.caches.sea_cells
            ),
            (32, 15, 8, 2)
        );
        assert_eq!(p.caches.far, Some((0.45, 128)));
    }
}
