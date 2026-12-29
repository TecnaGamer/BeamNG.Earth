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

// Each reader has its own grammar. In particular, "1" enables the European
// details but not road signs. Unknown switches cannot silently gain a default.
pub fn rule(id: &str, k: &str, raw: &str) -> Option<bool> {
    let stripped = || trim(raw).to_ascii_lowercase();
    Some(match id {
        "roadSigns" | "expNlRoadSigns" | "expPriorityStops" | "expGradeGuard"
        | "expTerrainBumps" | "expRoadFollow" | "expCliffWalls" | "expAiTunnels"
        | "expRailCollide" | "expRuralBank" | "expPitches" => raw == "on",
        "expStorefronts" => raw == "1",
        "expRoadRevamp" => match k {
            "BNE_FOOT_CLEAR" => raw != "off",
            "BNE_BATTER" => raw == "vanilla",
            "BNE_ROADSHAPE" => raw == "sheet",
            "BNE_ROADSURF_V3" => raw == "surface",
            "BNE_ROADSYS" => trim(raw).eq_ignore_ascii_case("surface"),
            "BNE_ROADSYS_AREAS" | "BNE_ROADSYS_XSEC" => trim(raw).eq_ignore_ascii_case("on"),
            _ => raw == "on",
        },
        "expWearStrips" => trim(raw).eq_ignore_ascii_case("on"),
        "expSurfaceOverlay" | "expNewSidewalks" | "expStaleRevisit" | "expLeafCycle" => {
            matches!(stripped().as_str(), "on" | "1" | "yes" | "true")
        }
        "standalonePaths" | "localPois" | "expEuScenery" | "expDropRails" | "expEntranceFlares"
        | "expTunnelLids" | "expWatertight" => {
            matches!(raw.to_ascii_lowercase().as_str(), "1" | "on" | "true")
        }
        "expCatenary" | "expRailCrossings" | "expRailTunnels" => {
            !matches!(raw, "" | "0" | "off" | "false")
        }
        "expRailCurves" => matches!(raw, "on" | "1" | "true"),
        "expCanadaLidar" => raw == "1",
        "expWinter" => matches!(
            stripped().as_str(),
            "on" | "1" | "yes" | "true" | "light" | "heavy" | "ice"
        ),
        "expWetRoads" => matches!(stripped().as_str(), "on" | "1" | "true" | "real" | "yes"),
        "expPuddlesV2" => trim(raw).eq_ignore_ascii_case("v2"),
        "expLocalSnow" => raw
            .split([',', ';'])
            .map(trim)
            .any(|s| s.eq_ignore_ascii_case("snowfield") || s.eq_ignore_ascii_case("snowfield=om")),
        "expLocalRoadState" => matches!(stripped().as_str(), "on" | "local" | "1" | "yes" | "true"),
        _ => return None,
    })
}

pub trait Env {
    type Error;
    fn get(&self, k: &str) -> Result<String, Self::Error>;
    fn numeric(&self, k: &str) -> Result<bool, Self::Error>;
    fn set_default(&self, k: &str, v: &str) -> Result<(), Self::Error>;
    fn unknown(&self, k: &str) -> Self::Error;

    fn on(&self, id: &str, k: &str) -> Result<bool, Self::Error> {
        match k {
            "BNE_BUMPS" | "BNE_DIRT_BUMP" | "BNE_DIRT_BANK" => self.numeric(k),
            "BNE_LIDARBC" | "BNE_HRDEM_NEAR" if self.get("BNE_HRDEM")? == "0" => Ok(false),
            _ => rule(id, k, &self.get(k)?).ok_or_else(|| self.unknown(k)),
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
            if !env.on(&self.id, k)? {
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
        assert_eq!(rule("roadSigns", "", "1"), Some(false));
        assert_eq!(rule("expWinter", "", " HeAVy "), Some(true));
        assert_eq!(rule("expLocalSnow", "", "x; Snowfield=OM "), Some(true));
        assert_eq!(rule("other", "", "1"), None);
    }
}
