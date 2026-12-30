//! Authoritative launcher settings and the restart page's effective view.
//! The saved value, value after parent gates, and manual overrides differ.
use crate::{
    experiment::{self, Env, Feature},
    player::{Choices, StartView},
    preparation,
    server_env::{self, Environment},
    snapshot::{self, boolean, Snapshot},
};
use earth_world::server_flags::{lexical::numeric, paths::space};
use serde_json::{json, Map, Value};
use std::{
    cell::RefCell,
    collections::{BTreeMap, BTreeSet, HashSet},
    ffi::{OsStr, OsString},
    sync::LazyLock,
};

type Versions = (Option<f64>, Option<f64>);
type Row = (
    String,
    Vec<(String, String)>,
    Option<String>,
    Option<f64>,
    Option<f64>,
);

struct Table {
    features: Vec<Feature>,
    versions: BTreeMap<String, Versions>,
}

static TABLE: LazyLock<Table> = LazyLock::new(|| {
    let rows: Vec<Row> = serde_json::from_str(include_str!("experiments.json"))
        .expect("embedded experimental settings schema");
    let mut features: Vec<Feature> = Vec::with_capacity(rows.len());
    let mut versions = BTreeMap::new();
    for (id, fields, parent, default_since, since) in rows {
        let parent = parent.map(|key| {
            features
                .iter()
                .position(|f| f.id == key)
                .expect("parent must precede dependent setting")
        });
        versions.insert(id.clone(), (default_since, since));
        features.push(Feature { id, fields, parent });
    }
    Table { features, versions }
});

fn cliffs(data: &Map<String, Value>) -> Value {
    let choice = |key: &str| data.get(key).and_then(Value::as_str);
    let detail = match data.get("cliffDetail").filter(|v| !v.is_null()) {
        None => match choice("quality") {
            Some(detail @ ("low" | "medium" | "extreme")) => detail,
            Some("ultra") => "high",
            _ => "normal",
        },
        Some(v) => v
            .as_str()
            .filter(|s| matches!(*s, "low" | "medium" | "high" | "extreme"))
            .unwrap_or("normal"),
    };
    json!({
        "naturalCliffs": boolean(data.get("naturalCliffs")) != Some(false),
        "cliffRoadCuts": boolean(data.get("cliffRoadCuts")) != Some(false),
        "cliffDetail": detail,
        "cliffTextures": if choice("cliffTextures") == Some("4k") { "4k" } else { "bundled" },
    })
}

struct Applied<'a>(RefCell<&'a mut Environment>);
impl Env for Applied<'_> {
    type Error = ();
    fn get(&self, key: &str) -> Result<String, ()> {
        Ok(self
            .0
            .borrow()
            .get(OsStr::new(key))
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_default())
    }
    fn numeric(&self, key: &str) -> Result<bool, ()> {
        Ok(numeric(&self.get(key)?)
            .and_then(|s| s.parse::<f64>().ok())
            .is_some_and(|n| n != 0.))
    }
    fn set_default(&self, key: &str, value: &str) -> Result<(), ()> {
        self.0
            .borrow_mut()
            .entry(key.into())
            .or_insert_with(|| value.into());
        Ok(())
    }
    fn unknown(&self, _: &str) {}
}

const GRID: &str = "BNGE_GROUND_SQUARE";
const SOURCE: &str = "BNE_GEN_GROUND";

fn selector(data: &Map<String, Value>) -> impl Fn(&str) -> bool + '_ {
    let version = data
        .get("version")
        .and_then(Value::as_f64)
        .filter(|v| v.is_finite())
        .unwrap_or(1.);
    move |id: &str| {
        let (on, since) = TABLE.versions[id];
        experiment::enabled(boolean(data.get(id)), version, on, since)
    }
}

fn photos(raw: &str) -> bool {
    matches!(
        raw.trim_matches(space).to_ascii_lowercase().as_str(),
        "off" | "0" | "no" | "false"
    )
}

fn cliffs_enabled(applied: &Applied<'_>) -> Result<bool, ()> {
    Ok(preparation::cliffs_enabled(
        &applied
            .get("BNE_CLIFFS")?
            .trim_matches(space)
            .to_ascii_lowercase(),
    ))
}

pub struct Publication {
    pub restart: String,
    pub cliffs: Option<String>,
}

pub fn apply(
    snapshot: &Snapshot,
    mut env: Environment,
    overlay: Environment,
) -> (Environment, Option<Publication>) {
    let mut applied = Applied(RefCell::new(&mut env));
    let data = snapshot.values();
    let saved = selector(data);
    let selected = |id: &str| Ok(saved(id));
    let features = &TABLE.features;
    // Capture only manual keys relevant to fixed settings. Never clone the
    // full launcher environment to compute the restart page.
    let manual: HashSet<&str> = features
        .iter()
        .flat_map(|f| f.fields.iter().map(|(key, _)| key.as_str()))
        .chain([GRID, SOURCE])
        .filter(|&key| {
            let base = applied.0.borrow();
            overlay
                .get(OsStr::new(key))
                .or_else(|| base.get(OsStr::new(key)))
                .is_some_and(|s| !s.is_empty())
        })
        .collect();
    let ok = experiment::apply(features, &applied, selected).is_ok();
    let ground = snapshot.ground();
    let target = applied.0.get_mut();
    server_env::default(target, GRID, ground.grid_override());
    server_env::default(target, SOURCE, ground.source_override());
    target.extend(overlay);
    let result = || -> Result<Publication, ()> {
        let mut fixed = experiment::fixed(features, &applied, selected, |key, wanted| {
            let env = applied.0.borrow();
            Ok(manual.contains(key)
                || env.get(OsStr::new(key)).map(OsString::as_os_str) != wanted.map(OsStr::new))
        })?;
        let square = numeric(&applied.get(GRID)?).and_then(|s| s.parse::<f64>().ok());
        if manual.contains(GRID) || (square == Some(2.)) != (ground.grid == "2") {
            fixed.push("groundGrid");
        }
        let photos = photos(&applied.get(SOURCE)?);
        if manual.contains(SOURCE) || photos != (ground.source == "photos") {
            fixed.push("groundSource");
        }
        let mut values = Map::new();
        for f in features {
            values.insert(f.id.clone(), Value::Bool(f.effective(features, &applied)?));
        }
        let mut published = None;
        if cliffs_enabled(&applied)? {
            let choice = cliffs(data);
            published = Some(choice.to_string());
            if let Value::Object(map) = choice {
                values.extend(map);
            }
        }
        Ok(Publication {
            restart: json!({"values":values,"fixed":fixed}).to_string(),
            cliffs: published,
        })
    };
    let view = if ok { result().ok() } else { None };
    (env, view)
}

/// A direct server uses its actual switch environment. Under supervision,
/// only typed experiment and cliff values may replace the saved choices.
/// Worker settings and the active grid always belong to the server.
pub(crate) fn server(
    saved: &Map<String, Value>,
    choices: &Choices,
    manual: &[&str],
    square: u32,
    env: &mut Environment,
) -> Result<StartView, ()> {
    let supervised = env
        .get(OsStr::new(server_env::ENABLED))
        .is_some_and(|v| v == "1");
    let given = env
        .get(OsStr::new(server_env::START))
        .map(|raw| snapshot::inherited(raw))
        .unwrap_or_default();
    let overrides = given.get("values").and_then(Value::as_object);
    let applied = Applied(RefCell::new(env));
    let mut values = Map::new();
    values.insert(
        "groundGrid".into(),
        if square == 2 { "2" } else { "1" }.into(),
    );
    values.insert(
        "groundSource".into(),
        if photos(&applied.get(SOURCE)?) {
            "photos"
        } else {
            "generated"
        }
        .into(),
    );
    values.insert(
        "serverCores".into(),
        choices
            .cores
            .map(|n| n.to_string())
            .unwrap_or_else(|| "auto".into())
            .into(),
    );
    values.insert(
        "serverCoreClass".into(),
        choices.core_class.unwrap_or("auto").into(),
    );
    values.insert(
        "serverPriority".into(),
        if choices.normal_priority {
            "normal"
        } else {
            "low"
        }
        .into(),
    );
    values.insert("models3dmr".into(), choices.models.into());
    values.insert("serverBorrowCores".into(), choices.borrow.into());

    let selected = selector(saved);
    let features = &TABLE.features;
    for feature in features {
        let on = match overrides {
            Some(fields) => fields
                .get(&feature.id)
                .and_then(Value::as_bool)
                .unwrap_or_else(|| {
                    selected(&feature.id)
                        && feature.parent.is_none_or(|i| selected(&features[i].id))
                }),
            None => feature.effective(features, &applied)?,
        };
        values.insert(feature.id.clone(), on.into());
    }
    if cliffs_enabled(&applied)? {
        if let Value::Object(map) = cliffs(saved) {
            for (name, value) in map {
                let typed = overrides.and_then(|fields| fields.get(&name)).filter(|v| {
                    (value.is_boolean() && v.is_boolean()) || (value.is_string() && v.is_string())
                });
                values.insert(name, typed.cloned().unwrap_or(value));
            }
        }
    }

    let mut fixed: BTreeSet<&str> = manual
        .iter()
        .copied()
        .filter(|s| values.contains_key(*s))
        .collect();
    if let Some(keys) = given.get("fixed").and_then(Value::as_array) {
        for key in keys.iter().filter_map(Value::as_str) {
            if matches!(key, "groundGrid" | "groundSource") || TABLE.versions.contains_key(key) {
                fixed.insert(key);
            }
        }
    }
    Ok(StartView {
        values,
        fixed: fixed.into_iter().map(str::to_owned).collect(),
        supervised,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn accepts_only_saved_switch_values() {
        for value in [json!(true), json!(1), json!(1.0), json!("true")] {
            assert_eq!(boolean(Some(&value)), Some(true));
        }
        for value in [json!(false), json!(0), json!(-0.0), json!("false")] {
            assert_eq!(boolean(Some(&value)), Some(false));
        }
        for value in [json!(2), json!(-1), json!("1"), json!("True"), json!(null)] {
            assert_eq!(boolean(Some(&value)), None);
        }
    }

    #[test]
    fn explicit_cliff_choices_take_precedence_over_presets() {
        let mut data = json!({"quality":"ultra", "naturalCliffs":"false", "cliffTextures":"4k"});
        assert_eq!(
            cliffs(data.as_object().unwrap()),
            json!({"cliffDetail":"high","naturalCliffs":false,"cliffRoadCuts":true,"cliffTextures":"4k"})
        );
        data["cliffDetail"] = json!("low");
        assert_eq!(cliffs(data.as_object().unwrap())["cliffDetail"], "low");
        data["cliffDetail"] = json!("unknown");
        assert_eq!(cliffs(data.as_object().unwrap())["cliffDetail"], "normal");
    }

    #[test]
    fn manual_and_dependent_settings_are_fixed_in_page_order() {
        let overlay = Environment::from([
            ("BNE_WINTER".into(), "heavy".into()),
            ("BNE_CLIFFS".into(), "on".into()),
            (GRID.into(), "2".into()),
            (SOURCE.into(), "off".into()),
        ]);
        let (_, view) = apply(&Snapshot::read(Path::new("")), Environment::new(), overlay);
        let view = view.unwrap();
        let page: Value = serde_json::from_str(&view.restart).unwrap();
        assert_eq!(page["values"]["expWinter"], true);
        assert_eq!(page["values"]["expLeafCycle"], true);
        assert_eq!(page["values"]["expLocalRoadState"], false);
        assert_eq!(
            page["fixed"],
            json!([
                "expWinter",
                "expLocalRoadState",
                "groundGrid",
                "groundSource"
            ])
        );
        assert_eq!(page["values"]["naturalCliffs"], true);
        assert!(view.cliffs.is_some());
    }

    #[test]
    fn disabled_parent_suppresses_child_defaults() {
        let base = Environment::from([
            ("BNE_WINTER".into(), "off".into()),
            ("BNE_CLIFFS".into(), "off".into()),
        ]);
        let (env, view) = apply(&Snapshot::read(Path::new("")), base, Environment::new());
        assert!(!env.contains_key(OsStr::new("BNE_LEAF_CYCLE")));
        let view = view.unwrap();
        let page: Value = serde_json::from_str(&view.restart).unwrap();
        assert_eq!(page["values"]["expLeafCycle"], false);
        assert_eq!(
            page["fixed"],
            json!([
                "expWinter",
                "expLeafCycle",
                "expLocalSnow",
                "expLocalRoadState"
            ])
        );
        assert!(view.cliffs.is_none());
        assert!(page["values"].get("naturalCliffs").is_none());
    }
}
