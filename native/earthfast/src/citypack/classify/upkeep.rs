//! Kept buildings wear the clean twins of their bands (more of them where the district's income index,
//! income.json, is lower: the index ranks districts from rich to poor).
use crate::citypack::hash::{h01, Key};
use crate::citypack::model::Design;
use crate::citypack::tables::{Tables, UpkeepCfg};

pub fn clean_share(t: &Tables, district: Option<&str>, zone_type: &str, cfg: &UpkeepCfg) -> f64 {
    let Some(income) = district.and_then(|c| t.income.get(c)) else { return 0.0 };
    let s = (cfg.clean_income - income) / cfg.span + cfg.zone_add.get(zone_type).copied().unwrap_or(0.0);
    cfg.max.min(s.max(0.0))
}

fn twin(t: &Tables, band: &str) -> String {
    let c = format!("{band}_clean");
    if t.bands.contains(&c) { c } else { band.to_string() }
}

pub fn apply(t: &Tables, d: &mut Design, district: Option<&str>, zone_type: &str) {
    let clean = h01(d.seed, &[Key::S("upkeep")]) < clean_share(t, district, zone_type, &t.rules.upkeep);
    d.extras.clean = Some(clean);
    if clean {
        d.ground_band = twin(t, &d.ground_band);
        d.upper_band = twin(t, &d.upper_band);
        d.top_band = d.top_band.as_deref().map(|n| twin(t, n));
        d.side_band = d.side_band.as_deref().map(|n| twin(t, n));
        d.upper_bands = d.upper_bands.iter().map(|n| twin(t, n)).collect();
        d.side_bands = d.side_bands.as_ref().map(|v| v.iter().map(|n| twin(t, n)).collect());
    }
}
