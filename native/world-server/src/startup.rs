//! Resolve the server's command line before any cache access, network
//! requests, GPU initialization or worker startup. The supervisor can ask
//! for the same plan without changing its own process environment.
use crate::server_flags::{
    self, core,
    schema::{DefaultValue, Flag, OPTIONS},
    Error, Value, IMAGERY_SOURCES,
};
use std::{
    collections::BTreeMap,
    convert::Infallible,
    ffi::OsString,
    path::{Path, PathBuf},
};

#[derive(Debug)]
pub struct Settings {
    pub user_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub regional_poles: String,
    pub bc_ortho: bool,
    pub ci: bool,
    pub telemetry: String,
    square: u32,
}

impl Settings {
    /// Metres per sample. Help and refusal usage must show the same block
    /// choices as the parser, including when validation returns no plan.
    pub fn square(&self) -> u32 {
        self.square
    }

    /// Take a single snapshot. An empty saved cache setting means use the home directory.
    pub fn read(
        home: &Path,
        saved_cache: Option<&Path>,
        get: impl Fn(&str) -> Option<OsString>,
    ) -> Self {
        let text = |key: &str| get(key).and_then(|v| v.into_string().ok());
        let square = text("BNGE_GROUND_SQUARE")
            .as_deref()
            .and_then(|v| server_flags::numeric(v)?.parse::<f64>().ok());
        #[cfg(windows)]
        let user_dir = get("LOCALAPPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| home.to_owned())
            .join("BeamNG")
            .join("BeamNG.drive")
            .join("current");
        #[cfg(not(windows))]
        let user_dir = home.join(".local/share/BeamNG/BeamNG.drive/current");
        Self {
            user_dir,
            cache_dir: saved_cache
                .filter(|p| !p.as_os_str().is_empty())
                .map(Path::to_owned)
                .unwrap_or_else(|| home.join(".cache/beamng-earth")),
            regional_poles: text("BNE_REGIONAL_POLES").unwrap_or_else(|| "europe".into()),
            bc_ortho: get("BNE_BCORTHO").is_none_or(|s| s != "0"),
            ci: get("CI").is_some_and(|v| !v.is_empty()),
            telemetry: text("BNE_TELEMETRY")
                .unwrap_or_else(|| "on".into())
                .to_lowercase(),
            square: if square == Some(2.) { 2 } else { 1 },
        }
    }

    fn imagery(&self) -> Vec<String> {
        // imagery.DEFAULT_CHAIN places the regional services before North
        // American mosaics. Private packed imagery is opt-in only.
        let regional = IMAGERY_SOURCES.iter().copied().filter(|&name| {
            !matches!(
                name,
                "md6in"
                    | "usgs"
                    | "eox2016"
                    | "naip"
                    | "naipusda"
                    | "bngs2"
                    | "bngs2fine"
                    | "bngaer"
                    | "bcortho"
            )
        });
        std::iter::once("md6in")
            .chain(regional)
            .chain(self.bc_ortho.then_some("bcortho"))
            .chain(["naipusda", "naip", "usgs", "eox2016"])
            .map(str::to_owned)
            .collect()
    }

    fn default_value(&self, default: DefaultValue) -> Option<Value> {
        use DefaultValue::*;
        Some(match default {
            Omit => Value::Boolean(false),
            Unset => return None,
            Int(v) => Value::Integer(v.into()),
            Float(v) => Value::Number(v),
            String(v) => Value::Text(v.into()),
            UserDir => Value::Path(self.user_dir.clone()),
            CacheDir => Value::Path(self.cache_dir.clone()),
            Poles => Value::Text(self.regional_poles.clone()),
            PrefetchKm => Value::Number(core::prefetch_km(3000.)),
            Spec(key) => match key {
                "workers" => Value::Integer(3),
                "hysteresis" => Value::Number(0.25),
                "radius" => Value::Number(80000.),
                "nice" => Value::Integer(10),
                "default_chain" => Value::Imagery(Some(self.imagery())),
                "tex_near" | "tex_far" => Value::Texture(256),
                "retex_rate" => Value::Number(8.),
                "status_interval" | "sse_tau_px" => Value::Number(0.),
                "road_processes" => Value::Integer(2),
                "detail_ring_m" => Value::Number(128.),
                "cli_duty" => Value::Number(0.25),
                _ => unreachable!("missing earthd parser default for {key}"),
            },
        })
    }

    /// Arguments start after --server. No settings or environment values
    /// are written here. Paths remain as parsed until the filesystem step.
    pub fn resolve(&self, args: &[OsString]) -> Result<Plan, Error> {
        let parsed = server_flags::parse_with_grid(args, self.square)?;
        if parsed.path("--cache-dir").is_none() {
            let path = self.cache_dir.to_string_lossy();
            if server_flags::paths::drive_relative(&path, char::is_alphabetic) {
                return Err(Error::Invalid(format!(
                    "--cache-dir: {}",
                    server_flags::paths::drive_message(&path)
                )));
            }
        }
        let mut values = parsed.into_values();
        for &Flag(name, _, default, _) in OPTIONS {
            if let std::collections::btree_map::Entry::Vacant(slot) = values.entry(name) {
                if let Some(value) = self.default_value(default) {
                    slot.insert(value);
                }
            }
        }
        let mesh = matches!(&values["--near-visual"],Value::Text(s) if matches!(s.as_str(),"mesh"|"detail"));
        values
            .entry("--cells")
            .or_insert(Value::Integer(if mesh { 64 } else { 32 }));
        let metres = if mesh { 1024 } else { 2048 };
        values
            .entry("--block")
            .or_insert(Value::Integer(metres / self.square as i64));
        values.entry("--horizon").or_insert(Value::Boolean(mesh));
        let usgs = matches!(&values["--imagery"],Value::Imagery(Some(chain)) if chain.iter().any(|source|source=="usgs"));
        values
            .entry("--colormatch")
            .or_insert_with(|| Value::Text(if usgs { "s2" } else { "off" }.into()));
        let uploads = core::uploads::<Infallible>(
            matches!(&values["--telemetry"],Value::Text(s) if s=="on"),
            || Ok(matches!(values["--offline"], Value::Boolean(true))),
            || Ok(self.ci),
            || Ok(self.telemetry.clone()),
        )
        .unwrap();
        Ok(Plan {
            values,
            uploads,
            square: self.square,
        })
    }
}

#[derive(Debug)]
pub struct Plan {
    values: BTreeMap<&'static str, Value>,
    /// The additional welcome-page consent check remains mandatory.
    pub uploads: bool,
    pub square: u32,
}

impl Plan {
    pub fn get(&self, name: &str) -> Option<&Value> {
        self.values.get(name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn settings(env: &[(&str, &str)]) -> Settings {
        Settings::read(Path::new("home"), None, |key| {
            env.iter().find(|(n, _)| *n == key).map(|(_, v)| v.into())
        })
    }
    fn resolve(settings: &Settings, args: &[&str]) -> Result<Plan, Error> {
        settings.resolve(&args.iter().map(OsString::from).collect::<Vec<_>>())
    }
    #[test]
    fn defaults_and_overrides() {
        let defaults = settings(&[]);
        let plan = defaults.resolve(&[]).unwrap();
        assert_eq!(plan.get("--port"), Some(&Value::Integer(47613)));
        assert_eq!(
            plan.get("--cache-dir"),
            Some(&Value::Path(PathBuf::from("home/.cache/beamng-earth")))
        );
        assert_eq!(plan.get("--route-prefetch-km"), Some(&Value::Number(3.0)));
        assert_eq!(plan.get("--cells"), Some(&Value::Integer(64)));
        assert_eq!(plan.get("--block"), Some(&Value::Integer(1024)));
        assert_eq!(plan.get("--horizon"), Some(&Value::Boolean(true)));
        assert_eq!(plan.get("--max-ram-gb"), None);
        assert_eq!(plan.get("--colormatch"), Some(&Value::Text("s2".into())));
        let user = resolve(
            &defaults,
            &[
                "--port",
                "0",
                "--cache-dir",
                "custom",
                "--no-horizon",
                "--imagery",
                "off",
            ],
        )
        .unwrap();
        assert_eq!(user.get("--cache-dir"), Some(&Value::Path("custom".into())));
        assert_eq!(user.get("--port"), Some(&Value::Integer(0)));
        assert_eq!(user.get("--horizon"), Some(&Value::Boolean(false)));
        assert_eq!(user.get("--imagery"), Some(&Value::Imagery(None)));
        assert_eq!(user.get("--colormatch"), Some(&Value::Text("off".into())));
    }

    #[test]
    fn reduced_grid_retains_extent() {
        for raw in ["2", " 2.0 ", "2e0", "２"] {
            let settings = settings(&[("BNGE_GROUND_SQUARE", raw)]);
            for (layout, cells, block, horizon) in [
                ("mesh", 64, 512, true),
                ("detail", 64, 512, true),
                ("terrain", 32, 1024, false),
            ] {
                let plan = resolve(&settings, &["--near-visual", layout]).unwrap();
                assert_eq!(plan.get("--cells"), Some(&Value::Integer(cells)));
                assert_eq!(plan.get("--block"), Some(&Value::Integer(block)));
                assert_eq!(plan.get("--horizon"), Some(&Value::Boolean(horizon)));
            }
            assert!(resolve(&settings, &["--near-visual", "terrain", "--block", "512"]).is_err());
        }
        assert_eq!(
            settings(&[("BNGE_GROUND_SQUARE", "0")])
                .resolve(&[])
                .unwrap()
                .square,
            1
        );
    }

    #[test]
    fn telemetry_is_opt_in_and_offline_takes_precedence() {
        let on = ["--telemetry", "on"];
        let empty = settings(&[]);
        assert!(!empty.resolve(&[]).unwrap().uploads);
        assert!(resolve(&empty, &on).unwrap().uploads);
        assert!(
            !resolve(&empty, &["--offline", "--telemetry", "on"])
                .unwrap()
                .uploads
        );
        for env in [
            [("CI", "1")],
            [("BNE_TELEMETRY", "Off")],
            [("BNE_TELEMETRY", "0")],
            [("BNE_TELEMETRY", "NO")],
        ] {
            assert!(!resolve(&settings(&env), &on).unwrap().uploads)
        }
    }

    #[test]
    fn saved_cache_can_be_overridden() {
        let settings = Settings::read(Path::new("home"), Some(Path::new("C:broken")), |_| None);
        assert!(
            matches!(settings.resolve(&[]),Err(Error::Invalid(s)) if s.contains("--cache-dir"))
        );
        assert!(resolve(&settings, &["--cache-dir", "D:/cache"]).is_ok());
    }

    #[test]
    fn default_imagery_order() {
        let list = settings(&[]).imagery();
        assert_eq!(&list[..3], ["md6in", "ct2023", "ma2025"]);
        assert_eq!(
            &list[list.len() - 5..],
            ["bcortho", "naipusda", "naip", "usgs", "eox2016"]
        );
        let no_bc = settings(&[("BNE_BCORTHO", "0")]).imagery();
        assert_eq!(
            no_bc,
            list.into_iter()
                .filter(|v| v != "bcortho")
                .collect::<Vec<_>>()
        );
    }
}
