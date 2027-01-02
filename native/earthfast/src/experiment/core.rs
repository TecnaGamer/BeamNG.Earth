//! Shared startup decisions for the launcher, world server and build helpers.
//! The page's order matters: a parent must be applied before its children.
pub struct Feature {
    pub id: String,
    pub fields: Vec<(String, String)>,
    pub parent: Option<usize>,
}

pub fn enabled(
    saved: Option<bool>,
    version: f64,
    default_since: Option<f64>,
    since: Option<f64>,
) -> bool {
    match default_since {
        Some(v) => version < v || saved != Some(false),
        None => saved == Some(true) && since.is_none_or(|v| version >= v),
    }
}

fn trim(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

/// Read by number() instead of a word list: on for any number but 0.
fn number(k: &str) -> bool {
    matches!(k, "BNE_BUMPS" | "BNE_DIRT_BUMP" | "BNE_DIRT_BANK")
}

/// Whether the value raw turns the variable k on, by the reader the world server itself uses for k (named at the
/// right). Each has its own grammar: "1" turns the European details on, but not the road signs. None: a variable
/// without a reader here, which ExperimentRules refuses at its start (known), so a new switch cannot read as off.
/// tests/test_experimental.py holds this table against every reader line of server/.
pub fn rule(k: &str, raw: &str) -> Option<bool> {
    let lower = || raw.to_ascii_lowercase();
    let stripped = || trim(raw).to_ascii_lowercase();
    Some(match k {
        // == "on"
        "BNE_ROADSIGNS" | "BNE_NL_ROADSIGNS" // roadsigns.ON / NL_ON
        | "BNE_SPEED_TAPERS" | "BNE_DECK_K_SPEED" | "BNE_RAIL_LIFECYCLE" | "BNE_RAIL_END_CLEAR"
        | "BNE_PLATFORM_ON_GROUND" | "BNE_RACEWAY_DIG" | "BNE_RACEWAY_PROPS"
        | "BNE_TUNNEL_ROAD_OVER" // (two readers, portals' == "on" and roads' != "off": on when both are)
        | "BNE_FAST_DECK_ENDS" | "BNE_FAST_GAP" | "BNE_FAST_DECK_GROUND" | "BNE_RAIL_ROAD_FIT"
        | "BNE_RAIL_SEAM_NATURAL" | "BNE_PITCHES" | "BNE_PRIORITY_STOPS" | "BNE_GRADE_GUARD"
        | "BNE_TERRAIN_BUMPS" | "BNE_ROAD_FOLLOW" | "BNE_ROAD_LIDAR" | "BNE_RURAL_BANK"
        | "BNE_CLIFF_WALLS" | "BNE_AI_TUNNELS" | "BNE_RAIL_COLLIDE" => raw == "on",
        // on unless "off": unset is on
        "BNE_FOOT_CLEAR" => raw != "off",
        "BNE_BATTER" => raw == "vanilla",
        "BNE_ROADSHAPE" => raw == "sheet",
        "BNE_ROADSURF_V3" => raw == "surface",
        "BNE_ROADSYS" => stripped() == "surface",
        "BNE_ROADSYS_AREAS" | "BNE_ROADSYS_XSEC" | "BNE_WEAR_STRIPS" => stripped() == "on",
        // roadmesh / roads / roadwear, sidewalks.V2, revisit.STALE_ON, leafcycle.ON
        // and, by shared readers: drivefeat's df_settings (the three), revisit.switch_on (the models' detail levels)
        "BNE_SURFACE_V2" | "BNE_SIDEWALK_V2" | "BNE_STALE_REVISIT" | "BNE_LEAF_CYCLE"
        | "BNE_NODE_MARKINGS" | "BNE_ROAD_ENDS" | "BNE_CALMING" | "BNE_3DMR_LOD" => {
            matches!(stripped().as_str(), "on" | "1" | "yes" | "true")
        }
        "BNE_EU_ROAD_DETAILS" | "BNE_FR_ROADS" | "BNE_FR_HOUSES" | "BNE_STANDALONE_PATHS"
        | "BNE_LOCALPOI" | "BNE_DROP_RAILS" | "BNE_ENTRANCE_FLARES" | "BNE_TUNNEL_LIDS"
        | "BNE_WATERTIGHT" => matches!(lower().as_str(), "1" | "on" | "true"),
        "BNE_STOREFRONTS" => raw == "1", // buildings.storefronts_on
        "BNE_CATENARY" | "BNE_RAIL_XING" | "BNE_RAIL_TUNNELS" => {
            !matches!(raw, "" | "0" | "off" | "false")
        }
        "BNE_RAIL_CURVES" => matches!(raw, "on" | "1" | "true"), // roadsmooth.RAIL_ON (no folding)
        "BNE_LIDARBC" | "BNE_HRDEM_NEAR" => raw == "1", // (and dem.HRDEM: Env::on)
        "BNE_WINTER" => matches!(
            stripped().as_str(),
            "on" | "1" | "yes" | "true" | "light" | "heavy" | "ice"
        ),
        "BNE_WET_ROADS" => matches!(stripped().as_str(), "on" | "1" | "true" | "real" | "yes"),
        "BNE_PUDDLES" => stripped() == "v2", // weather.PUDDLES_V2
        // snowfield.ON: the comma (or semicolon) list holds snowfield or snowfield=om
        "BNE_LOCAL_WEATHER" => raw
            .split([',', ';'])
            .map(trim)
            .any(|s| s.eq_ignore_ascii_case("snowfield") || s.eq_ignore_ascii_case("snowfield=om")),
        // roadstate.SWITCH
        "BNE_ROAD_STATE" => matches!(stripped().as_str(), "on" | "local" | "1" | "yes" | "true"),
        // budget.full_speed (Windows only; how the server runs, not a build switch)
        "BNGE_FULL_SPEED" => matches!(stripped().as_str(), "1" | "on" | "yes" | "true"),
        _ => return None,
    })
}

/// Has the variable k a reader here?
pub fn known(k: &str) -> bool {
    number(k) || rule(k, "").is_some()
}

pub trait Env {
    type Error;
    fn get(&self, k: &str) -> Result<String, Self::Error>;
    fn numeric(&self, k: &str) -> Result<bool, Self::Error>;
    fn set_default(&self, k: &str, v: &str) -> Result<(), Self::Error>;
    fn unknown(&self, k: &str) -> Self::Error;

    fn on(&self, k: &str) -> Result<bool, Self::Error> {
        match k {
            _ if number(k) => self.numeric(k),
            "BNE_LIDARBC" | "BNE_HRDEM_NEAR" if self.get("BNE_HRDEM")? == "0" => Ok(false),
            _ => rule(k, &self.get(k)?).ok_or_else(|| self.unknown(k)),
        }
    }

    fn road_gate(&self) -> Result<bool, Self::Error> {
        Ok(!matches!(
            trim(&self.get("BNE_WINTER")?).to_ascii_lowercase().as_str(),
            "light" | "heavy" | "ice"
        ) && !matches!(
            trim(&self.get("BNE_WINTER_ROADS")?)
                .to_ascii_lowercase()
                .as_str(),
            "off" | "0" | "no" | "false"
        ))
    }
}

impl Feature {
    pub fn value<E: Env>(&self, env: &E) -> Result<bool, E::Error> {
        for (k, _) in &self.fields {
            if !env.on(k)? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    pub fn gate<E: Env>(&self, env: &E) -> Result<bool, E::Error> {
        Ok(self.id != "expLocalRoadState" || env.road_gate()?)
    }

    pub fn allowed<E: Env>(&self, features: &[Feature], env: &E) -> Result<bool, E::Error> {
        match self.parent {
            None => Ok(true),
            Some(parent) => features[parent].value(env),
        }
    }

    pub fn effective<E: Env>(&self, features: &[Feature], env: &E) -> Result<bool, E::Error> {
        if !self.value(env)? {
            return Ok(false);
        }
        if let Some(parent) = self.parent {
            if !features[parent].effective(features, env)? {
                return Ok(false);
            }
        }
        self.gate(env)
    }
}

/// An explicit environment value wins, including an explicit off. For a
/// child, test the parent's actual value after its defaults were applied.
pub fn apply<'a, E: Env>(
    features: &'a [Feature],
    env: &E,
    mut selected: impl FnMut(&str) -> Result<bool, E::Error>,
) -> Result<Vec<&'a str>, E::Error> {
    let mut ids = Vec::new();
    for f in features {
        if !selected(&f.id)? || !f.allowed(features, env)? {
            continue;
        }
        for (key, value) in &f.fields {
            env.set_default(key, value)?;
        }
        if f.value(env)? {
            ids.push(f.id.as_str())
        }
    }
    Ok(ids)
}

pub fn fixed<'a, E: Env>(
    features: &'a [Feature],
    env: &E,
    mut selected: impl FnMut(&str) -> Result<bool, E::Error>,
    mut overridden: impl FnMut(&str, Option<&str>) -> Result<bool, E::Error>,
) -> Result<Vec<&'a str>, E::Error> {
    let mut ids = Vec::new();
    for f in features {
        let want = selected(&f.id)? && f.allowed(features, env)?;
        let mut changed = false;
        for (key, value) in &f.fields {
            if overridden(key, want.then_some(value.as_str()))? {
                changed = true;
                break;
            }
        }
        if changed
            || (f
                .parent
                .is_some_and(|p| ids.contains(&features[p].id.as_str()))
                && !f.allowed(features, env)?)
            || !f.gate(env)?
        {
            ids.push(f.id.as_str())
        }
    }
    Ok(ids)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::RefCell, collections::BTreeMap};
    #[derive(Default)]
    struct Map(RefCell<BTreeMap<String, String>>);
    impl Env for Map {
        type Error = ();
        fn get(&self, k: &str) -> Result<String, ()> {
            Ok(self.0.borrow().get(k).cloned().unwrap_or_default())
        }
        fn numeric(&self, _: &str) -> Result<bool, ()> {
            unreachable!()
        }
        fn set_default(&self, k: &str, v: &str) -> Result<(), ()> {
            self.0
                .borrow_mut()
                .entry(k.into())
                .or_insert_with(|| v.into());
            Ok(())
        }
        fn unknown(&self, _: &str) {}
    }
    #[test]
    fn respect_manual_parent_and_preserve_order() {
        let f = [
            Feature {
                id: "expWinter".into(),
                fields: vec![("BNE_WINTER".into(), "on".into())],
                parent: None,
            },
            Feature {
                id: "expLocalRoadState".into(),
                fields: vec![("BNE_ROAD_STATE".into(), "local".into())],
                parent: Some(0),
            },
        ];
        let env = Map::default();
        env.set_default("BNE_WINTER", "off").unwrap();
        assert!(apply(&f, &env, |_| Ok(true)).unwrap().is_empty());
        assert_eq!(env.get("BNE_ROAD_STATE").unwrap(), "");
        assert_eq!(
            fixed(&f, &env, |_| Ok(true), |k, _| Ok(k == "BNE_WINTER")).unwrap(),
            ["expWinter", "expLocalRoadState"]
        );
        assert_eq!(
            apply(&f, &Map::default(), |_| Ok(true)).unwrap(),
            ["expWinter", "expLocalRoadState"]
        );
    }
    #[test]
    fn migration_and_reader_grammars() {
        assert!(enabled(Some(false), 4.5, Some(5.), None));
        assert!(!enabled(Some(false), 5., Some(5.), None));
        assert!(enabled(Some(true), -1., None, None));
        assert_eq!(rule("BNE_ROADSIGNS", "1"), Some(false));
        assert_eq!(rule("BNE_WINTER", " HeAVy "), Some(true));
        assert_eq!(rule("BNE_LOCAL_WEATHER", "x; Snowfield=OM "), Some(true));
        assert_eq!(rule("BNE_OTHER", "1"), None);
    }
    #[test]
    fn switches_of_the_2026_12_batch() {
        for k in ["BNE_STANDALONE_PATHS", "BNE_LOCALPOI"] {
            for on in ["1", "ON", "True"] {
                assert_eq!(rule(k, on), Some(true), "{k} {on}");
            }
            assert_eq!(rule(k, "yes"), Some(false));
            assert_eq!(rule(k, " on "), Some(false));
        }
        assert_eq!(rule("BNE_STOREFRONTS", "1"), Some(true));
        assert_eq!(rule("BNE_STOREFRONTS", "on"), Some(false));
        for k in [
            "BNE_PITCHES",
            "BNE_RURAL_BANK",
            "BNE_ROAD_LIDAR",
            "BNE_RAIL_END_CLEAR",
            "BNE_PLATFORM_ON_GROUND",
        ] {
            assert_eq!(rule(k, "on"), Some(true), "{k}");
            assert_eq!(rule(k, "1"), Some(false), "{k}");
            assert_eq!(rule(k, ""), Some(false), "{k}");
        }
        // unset is on: only "off" turns it off
        assert_eq!(rule("BNE_FOOT_CLEAR", ""), Some(true));
        assert_eq!(rule("BNE_FOOT_CLEAR", "off"), Some(false));
        assert!(known("BNE_BUMPS") && known("BNE_FOOT_CLEAR"));
        assert!(!known("BNE_SUBSEA_RELAX"));
    }
    #[test]
    fn mapped_driving_features_and_model_lod() {
        for k in [
            "BNE_NODE_MARKINGS",
            "BNE_ROAD_ENDS",
            "BNE_CALMING",
            "BNE_3DMR_LOD",
        ] {
            assert!(known(k), "{k}");
            for on in ["on", "ON", " on ", "1", "true", "True", "yes"] {
                assert_eq!(rule(k, on), Some(true), "{k} {on:?}");
            }
            for off in ["", "off", "0", "false", "no", "2", "x"] {
                assert_eq!(rule(k, off), Some(false), "{k} {off:?}");
            }
        }
    }
    #[test]
    fn full_speed_on_windows() {
        assert!(known("BNGE_FULL_SPEED"));
        for on in ["1", "on", "ON", " on ", "yes", "true", "True"] {
            assert_eq!(rule("BNGE_FULL_SPEED", on), Some(true), "{on:?}");
        }
        for off in ["", "off", "0", "false", "no", "2", "x"] {
            assert_eq!(rule("BNGE_FULL_SPEED", off), Some(false), "{off:?}");
        }
    }
}
