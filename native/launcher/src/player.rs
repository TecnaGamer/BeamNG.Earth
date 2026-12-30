//! World-server performance settings, before any process tuning, workers or
//! log threads. The caller owns the server environment and its lifetime.
use crate::{
    restart_view,
    server_env::{Environment, SNAPSHOT},
    snapshot::{self, boolean},
};
use earth_world::{
    membudget::startup::{Budget, CacheSizes, Settings as MemorySettings},
    placement::{Placement, Policy, Snapshot},
    server_flags::{lexical::numeric, Value as Flag},
    startup::Plan,
};
use serde_json::{Map, Value};
use std::{ffi::OsStr, path::Path};

const CORES: &str = "BNGE_SERVER_CORES";
const CLASS: &str = "BNGE_SERVER_CORE_CLASS";
const RAM: &str = "BNGE_MAX_RAM_GB";
const MODELS: &str = "BNE_3DMR";
const LEND: &str = "BNGE_CATCHUP_LEND";
const DEFAULT_NICE: i64 = 10;

#[derive(Debug, PartialEq)]
pub struct Choices {
    pub cores: Option<u8>,
    pub core_class: Option<&'static str>,
    pub normal_priority: bool,
    pub max_ram_gb: Option<f64>,
    pub models: bool,
    pub borrow: bool,
    pub teleport_full: bool,
}

impl Choices {
    fn read(saved: &Map<String, Value>, env: &Environment) -> Self {
        let text = |name: &str| saved.get(name).and_then(Value::as_str);
        let cores = match text("serverCores") {
            Some(v @ ("1" | "2" | "3" | "4" | "6" | "8")) => v.parse().ok(),
            _ => None,
        };
        let core_class = match text("serverCoreClass") {
            Some("performance") => Some("performance"),
            Some("efficiency") => Some("efficiency"),
            _ => None,
        };
        let max_ram_gb = text("maxRamGb")
            .and_then(numeric)
            .and_then(|n| n.parse::<f64>().ok())
            .filter(|&n| n > 0. && n < 1e6);
        let teleport_full = match env
            .get(OsStr::new("BNGE_TELEPORT_FULL"))
            .and_then(|s| s.to_str())
        {
            Some("0") => false,
            Some("1") => true,
            _ => boolean(saved.get("teleportPriority")) == Some(true),
        };
        Self {
            cores,
            core_class,
            normal_priority: text("serverPriority") == Some("normal"),
            max_ram_gb,
            models: boolean(saved.get("models3dmr")) != Some(false),
            borrow: boolean(saved.get("serverBorrowCores")) != Some(false),
            teleport_full,
        }
    }
}

/// The server's view for the settings page. The supervisor marker is
/// informational. A restart still requires a live supervisor, its remaining
/// restart budget and the game session's restart key.
pub struct StartView {
    pub values: Map<String, Value>,
    pub fixed: Vec<String>,
    pub supervised: bool,
}

pub struct Performance {
    /// Read after the CLI and saved limits have been applied. The host
    /// supplies its observed installed RAM when resolving cache sizes.
    pub memory: Result<MemorySettings, &'static str>,
    /// None for --pin off. The host supplies topology only if enabled.
    pub placement: Option<Policy>,
    pub view: Option<StartView>,
    /// The exact read used for these choices, retained for the restart page.
    pub saved: Map<String, Value>,
    pub choices: Choices,
    pub nice: i64,
    pub load_boost: bool,
    pub fixed: Vec<&'static str>,
    pub notes: Vec<String>,
}

pub struct Resources {
    pub memory: Budget,
    pub placement: Option<Placement>,
}

impl Performance {
    /// Use a single RAM measurement to size workers and choose the CPU
    /// share. Skip the topology callback entirely for an unpinned server.
    pub fn resources(
        &self,
        installed_gb: Option<f64>,
        caches: CacheSizes,
        topology: impl FnOnce() -> Snapshot,
    ) -> Result<Resources, &'static str> {
        let memory = self
            .memory
            .as_ref()
            .map_err(|&key| key)?
            .resolve(installed_gb, caches)?;
        let placement = self
            .placement
            .as_ref()
            .map(|policy| policy.plan(topology(), memory.small_machine))
            .transpose()
            .map_err(|_| "invalid CPU placement request")?;
        Ok(Resources { memory, placement })
    }
}

// Saved RAM budgets use the original six-significant-figure spelling for
// both worker inheritance and startup notes. Choose notation after rounding.
fn budget(n: f64) -> String {
    let rounded = format!("{n:.5e}");
    let (mantissa, exponent) = rounded.split_once('e').unwrap();
    let e: i32 = exponent.parse().unwrap();
    if !(-4..6).contains(&e) {
        let digits = mantissa.trim_end_matches('0').trim_end_matches('.');
        return format!("{digits}e{e:+03}");
    }
    let places = (5 - e) as usize;
    let number = format!("{n:.places$}");
    if places == 0 {
        number
    } else {
        number
            .trim_end_matches('0')
            .trim_end_matches('.')
            .to_owned()
    }
}

/// Plan a direct start or consume the supervisor's snapshot. This consumes
/// the snapshot key so workers cannot inherit it. No process state changes.
pub fn prepare(plan: &Plan, env: &mut Environment) -> Performance {
    let profile = match plan.get("--user-dir") {
        Some(Flag::Path(p)) => p.as_path(),
        _ => Path::new(""),
    };
    let saved = snapshot::server_settings(profile, env.remove(OsStr::new(SNAPSHOT)).as_deref());
    let choices = Choices::read(&saved, env);
    let mut nice = match plan.get("--nice") {
        Some(Flag::Integer(v)) => *v,
        _ => DEFAULT_NICE,
    };
    let boost = match plan.get("--load-boost") {
        Some(Flag::Text(v)) => Some(v == "on"),
        _ => None,
    };
    if let Some(Flag::Number(n)) = plan.get("--max-ram-gb") {
        let mut value = String::new();
        if *n > 0. {
            snapshot::float(&mut value, *n).expect("valid exponent in RAM option");
        } else {
            value.push_str("auto");
        }
        env.insert(RAM.into(), value.into());
    }
    let mut notes = Vec::new();
    let mut fixed = Vec::new();
    // Preserve the fixed-setting order reported by earthd.start_cores.
    let manual = |key: &str| env.get(OsStr::new(key)).is_some_and(|s| !s.is_empty());
    let fixed_cores = manual(CORES);
    let fixed_class = manual(CLASS);
    let fixed_models = manual(MODELS);
    let fixed_ram = manual(RAM);
    let fixed_lend = boost.is_some() || env.contains_key(OsStr::new(LEND));
    for (key, present) in [
        ("serverCores", fixed_cores),
        ("serverCoreClass", fixed_class),
        ("models3dmr", fixed_models),
        ("serverPriority", nice != DEFAULT_NICE),
        ("serverBorrowCores", fixed_lend),
    ] {
        if present {
            fixed.push(key);
        }
    }
    if let Some(n) = choices.cores.filter(|_| !fixed_cores) {
        env.insert(CORES.into(), n.to_string().into());
        notes.push(format!("{n} cores"));
    }
    if let Some(class) = choices.core_class.filter(|_| !fixed_class) {
        env.insert(CLASS.into(), class.into());
        notes.push(format!("{class} cores first"));
    }
    if choices.normal_priority && nice == DEFAULT_NICE {
        nice = 0;
        notes.push("normal priority".into());
    }
    if let Some(gb) = choices.max_ram_gb.filter(|_| !fixed_ram) {
        let value = budget(gb);
        notes.push(format!("at most {value} GB of memory"));
        env.insert(RAM.into(), value.into());
    }
    if !choices.models && !fixed_models {
        env.insert(MODELS.into(), "off".into());
        notes.push("no 3dmr.eu models".into());
    }
    // An explicit --load-boost or any lend variable, even an empty one,
    // wins over the settings page for both kinds of borrowing.
    if !choices.borrow && !fixed_lend {
        env.insert(LEND.into(), "0".into());
        notes.push("no game cores borrowed".into());
    }
    let view = if profile.as_os_str().is_empty() {
        None
    } else {
        restart_view::server(&saved, &choices, &fixed, plan.square, env).ok()
    };
    let text = |key: &str| {
        env.get(OsStr::new(key))
            .and_then(|v| v.to_str())
            .unwrap_or_default()
    };
    let placement = matches!(plan.get("--pin"), Some(Flag::Text(mode)) if mode=="on")
        .then(|| Policy::read(text(CORES), text(CLASS)));
    let memory = MemorySettings::read(|key| env.get(OsStr::new(key)).and_then(|s| s.to_str()));
    Performance {
        memory,
        placement,
        view,
        saved,
        nice,
        load_boost: boost.unwrap_or(fixed_lend || choices.borrow),
        choices,
        fixed,
        notes,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_world::startup::Settings;
    use serde_json::json;

    fn plan(args: &[&str]) -> Plan {
        Settings::read(Path::new(""), None, |_| None)
            .resolve(&args.iter().map(Into::into).collect::<Vec<_>>())
            .unwrap()
    }

    fn inherited() -> Environment {
        let data = json!({
            "serverCores": "4",
            "serverCoreClass": "performance",
            "serverPriority": "normal",
            "models3dmr": "false",
            "serverBorrowCores": 0,
            "teleportPriority": true,
            "maxRamGb": "8.25",
        });
        Environment::from([(SNAPSHOT.into(), data.to_string().into())])
    }

    #[test]
    fn snapshot_is_consumed_before_worker_environment_is_used() {
        let mut env = inherited();
        let result = prepare(&plan(&[]), &mut env);
        assert_eq!(result.nice, 0);
        assert!(!result.load_boost);
        assert!(result.choices.teleport_full);
        assert!(result.fixed.is_empty());
        assert_eq!(result.saved["serverCores"], "4");
        assert_eq!(
            result.notes,
            [
                "4 cores",
                "performance cores first",
                "normal priority",
                "at most 8.25 GB of memory",
                "no 3dmr.eu models",
                "no game cores borrowed",
            ]
        );
        assert!(!env.contains_key(OsStr::new(SNAPSHOT)));
        for (key, value) in [
            (CORES, "4"),
            (CLASS, "performance"),
            (RAM, "8.25"),
            (MODELS, "off"),
            (LEND, "0"),
        ] {
            assert_eq!(env[OsStr::new(key)], value);
        }
    }

    #[test]
    fn manual_settings_override_snapshot_in_restart_page_order() {
        let mut env = inherited();
        for (key, value) in [
            (CORES, "1"),
            (CLASS, "efficiency"),
            (RAM, "6"),
            (MODELS, "on"),
            (LEND, ""),
            ("BNGE_TELEPORT_FULL", "0"),
        ] {
            env.insert(key.into(), value.into());
        }
        let result = prepare(&plan(&["--nice=2", "--max-ram-gb=0"]), &mut env);
        assert!(result.notes.is_empty());
        assert_eq!(result.nice, 2);
        assert!(result.load_boost);
        assert!(!result.choices.teleport_full);
        assert_eq!(
            result.fixed,
            [
                "serverCores",
                "serverCoreClass",
                "models3dmr",
                "serverPriority",
                "serverBorrowCores"
            ]
        );
        assert_eq!(env[OsStr::new(RAM)], "auto");
        assert_eq!(env[OsStr::new(LEND)], "");
    }

    #[test]
    fn explicit_boost_controls_both_borrowing_paths() {
        for (option, expected) in [("--load-boost=on", true), ("--load-boost=off", false)] {
            let mut env = inherited();
            env.insert(CORES.into(), "".into());
            let result = prepare(&plan(&[option, "--max-ram-gb=6"]), &mut env);
            assert_eq!(result.load_boost, expected);
            assert_eq!(result.fixed, ["serverBorrowCores"]);
            assert!(!env.contains_key(OsStr::new(LEND)));
            assert_eq!(env[OsStr::new(CORES)], "4");
            assert_eq!(env[OsStr::new(RAM)], "6.0");
        }
    }

    #[test]
    fn wrong_types_and_unrecognized_choices_preserve_defaults() {
        let data = json!({"serverCores": 4, "maxRamGb": 8, "serverPriority": "NORMAL",
            "serverCoreClass": "both", "teleportPriority": "1", "serverBorrowCores": "0"});
        let mut env = Environment::from([(SNAPSHOT.into(), data.to_string().into())]);
        let result = prepare(&plan(&[]), &mut env);
        assert!(env.is_empty());
        assert!(result.notes.is_empty());
        assert_eq!(result.nice, DEFAULT_NICE);
        assert!(result.load_boost);
        assert!(!result.choices.teleport_full);
    }

    #[test]
    fn ram_bounds_and_log_spelling() {
        for (raw, expected) in [
            ("1_0", Some("10")),
            ("0.000099999999", Some("0.0001")),
            ("999999.9", Some("1e+06")),
            ("2.1439291e-9", Some("2.14393e-09")),
            ("３.２５", Some("3.25")),
            ("0", None),
            ("inf", None),
            ("nan", None),
            ("1000000", None),
            ("-1", None),
        ] {
            let mut env =
                Environment::from([(SNAPSHOT.into(), json!({"maxRamGb":raw}).to_string().into())]);
            prepare(&plan(&[]), &mut env);
            assert_eq!(
                env.get(OsStr::new(RAM)).and_then(|v| v.to_str()),
                expected,
                "{raw}"
            );
        }
    }

    #[test]
    fn invalid_supervisor_snapshot_never_falls_back_to_disk() {
        let dir = std::env::temp_dir().join(format!("earth-player-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        std::fs::create_dir(dir.join("settings")).unwrap();
        std::fs::write(
            dir.join("settings/beamngEarth.json"),
            br#"{"serverCores":"6"}"#,
        )
        .unwrap();
        let start = Settings::read(Path::new(""), None, |_| None)
            .resolve(&["--user-dir".into(), dir.clone().into_os_string()])
            .unwrap();
        for invalid in [
            "".to_owned(),
            "{}".into(),
            "{".into(),
            "[]".into(),
            serde_json::json!({"serverCores":"2","padding":" ".repeat(snapshot::MAX_UNITS)})
                .to_string(),
        ] {
            let mut env = Environment::from([(SNAPSHOT.into(), invalid.into())]);
            assert_eq!(prepare(&start, &mut env).choices.cores, None);
            assert!(env.is_empty());
        }
        let mut env = Environment::new();
        assert_eq!(prepare(&start, &mut env).choices.cores, Some(6));
        assert_eq!(env[OsStr::new(CORES)], "6");
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    fn typed_supervisor_fields_cannot_override_runtime_or_performance_choices() {
        let mut env = inherited();
        let given = json!({
            "values": {
                "expWinter": 0, "expDropRails": false, "groundSource": "photos",
                "serverCores": "8", "groundGrid": "1", "naturalCliffs": 1,
                "cliffDetail": "high", "serverPriority": "low",
            },
            "fixed": ["expWinter", null, "expWinter", "serverCores", {}, "groundSource", "cliffDetail"]
        });
        env.insert("BNGEARTH_START_SETTINGS".into(), given.to_string().into());
        env.insert("BNGEARTH_RESTARTABLE".into(), "1".into());
        env.insert("BNE_CLIFFS".into(), "on".into());
        let plan = Settings::read(Path::new(""), None, |k| {
            (k == "BNGE_GROUND_SQUARE").then(|| "2".into())
        })
        .resolve(&["--nice=2".into()])
        .unwrap();
        let view = prepare(&plan, &mut env).view.unwrap();
        assert!(view.supervised);
        assert_eq!(view.values["expWinter"], true);
        assert_eq!(view.values["expDropRails"], false);
        assert_eq!(view.values["groundSource"], "generated");
        assert_eq!(view.values["groundGrid"], "2");
        assert_eq!(view.values["serverCores"], "4");
        assert_eq!(view.values["serverPriority"], "normal");
        assert_eq!(view.values["cliffDetail"], "high");
        assert_eq!(view.values["naturalCliffs"], true);
        assert_eq!(view.fixed, ["expWinter", "groundSource", "serverPriority"]);
    }

    #[test]
    fn direct_starts_and_invalid_handoffs_use_actual_runtime_switches() {
        for raw in [None, Some("{"), Some("[]"), Some(r#"{"values":[]}"#)] {
            let mut env = inherited();
            if let Some(raw) = raw {
                env.insert("BNGEARTH_START_SETTINGS".into(), raw.into());
            }
            env.insert("BNE_WINTER".into(), "ice".into());
            env.insert("BNE_ROAD_STATE".into(), "local".into());
            env.insert("BNE_GEN_GROUND".into(), " False ".into());
            env.insert("BNGEARTH_RESTARTABLE".into(), "on".into());
            let view = prepare(&plan(&[]), &mut env).view.unwrap();
            assert!(!view.supervised);
            assert_eq!(view.values["expWinter"], true);
            assert_eq!(view.values["expLocalRoadState"], false);
            assert_eq!(view.values["expDropRails"], false);
            assert_eq!(view.values["groundSource"], "photos");
            assert!(!view.values.contains_key("cliffDetail"));
        }
    }

    #[test]
    fn partial_supervisor_data_preserves_saved_parent_gates() {
        let mut env = Environment::from([
            (
                SNAPSHOT.into(),
                json!({"version":5,"expWinter":false,"expLeafCycle":true})
                    .to_string()
                    .into(),
            ),
            (
                "BNGEARTH_START_SETTINGS".into(),
                r#"{"values":{"cliffDetail":"low"}}"#.into(),
            ),
            ("BNE_LEAF_CYCLE".into(), "on".into()),
            ("BNE_WINTER".into(), "on".into()),
        ]);
        let view = prepare(&plan(&[]), &mut env).view.unwrap();
        assert_eq!(view.values["expWinter"], false);
        assert_eq!(view.values["expLeafCycle"], false);
        assert!(!view.values.contains_key("cliffDetail"));
    }

    #[test]
    fn no_profile_means_no_restart_page() {
        assert!(prepare(&plan(&["--user-dir="]), &mut inherited())
            .view
            .is_none());
    }

    #[test]
    fn pin_policy_uses_resolved_overrides_only_when_enabled() {
        use earth_world::placement::{Snapshot, Topology};
        let mut env = inherited();
        assert!(prepare(&plan(&["--pin=off"]), &mut env).placement.is_none());
        let mut env = inherited();
        env.insert(CORES.into(), "2".into());
        let policy = prepare(&plan(&[]), &mut env).placement.unwrap();
        assert_eq!(policy.mode, "performance");
        let snapshot = Snapshot {
            usable: (0..8).collect(),
            topology: Topology::Linux {
                groups: (0..8).map(|n| vec![n]).collect(),
                tasks: Some(1),
                unreadable: false,
                unknown: false,
            },
            classes: Err("not read".into()),
        };
        let split = policy.plan(snapshot, true).unwrap().split.unwrap();
        assert_eq!(split.server, [6, 7].into_iter().collect());
    }
    #[test]
    fn resource_plan_observes_only_the_hardware_it_needs() {
        let per = prepare(&plan(&["--pin=off", "--max-ram-gb=2"]), &mut inherited());
        let r = per
            .resources(Some(32.), CacheSizes::default(), || panic!("pin off"))
            .unwrap();
        assert!(r.placement.is_none());
        assert_eq!(r.memory.tier, "lean");
        assert!(!r.memory.small_machine);

        let per = prepare(
            &plan(&["--max-ram-gb=2"]),
            &mut Environment::from([(SNAPSHOT.into(), "{}".into())]),
        );
        let r = per
            .resources(Some(32.), CacheSizes::default(), || Snapshot {
                usable: (0..8).collect(),
                topology: earth_world::placement::Topology::Linux {
                    groups: (0..8).map(|i| vec![i]).collect(),
                    tasks: Some(1),
                    unreadable: false,
                    unknown: false,
                },
                classes: Err("unreadable".into()),
            })
            .unwrap();
        assert_eq!(r.memory.tier, "lean");
        assert_eq!(r.placement.unwrap().split.unwrap().server.len(), 2);
    }
}
