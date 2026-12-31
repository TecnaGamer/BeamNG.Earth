//! BNJ1 worker startup. The caller supplies platform path facts and applies
//! environment changes before initializing any terrain or network services.

pub const INIT: [&str; 18] = [
    "v",
    "app",
    "host_pid",
    "user_dir",
    "cache_dir",
    "out_dir",
    "offline",
    "roads",
    "grading",
    "road_widths",
    "surface",
    "sea",
    "gas_stations",
    "regional_poles",
    "bridge_profile",
    "log_level",
    "blockcache_mb",
    "run",
];

pub enum Value {
    Null,
    Flag,
    Whole(u64),
    Text(String),
    Invalid,
}

fn printable(text: &str, max: usize) -> bool {
    text.len() <= max && text.bytes().all(|b| (32..=126).contains(&b))
}
fn folder(text: &str, absolute: bool) -> bool {
    absolute && !text.is_empty() && text.chars().take(4097).count() <= 4096 && !text.contains('\0')
}

/// First invalid header field in protocol order. Validate the optional
/// run separately, after the header and before probing the filesystem.
pub fn invalid_header(values: [Value; 18], absolute: [bool; 3]) -> Option<&'static str> {
    INIT.into_iter().zip(values).find_map(|(name, value)| {
        use Value::*;
        let valid = match (name, value) {
            ("v", Whole(1)) => true,
            ("app", Text(s)) => !s.is_empty() && printable(&s, 80),
            ("host_pid", Whole(1..=4_294_967_295)) => true,
            ("user_dir", Text(s)) => folder(&s, absolute[0]),
            ("cache_dir", Text(s)) => folder(&s, absolute[1]),
            ("out_dir", Text(s)) => folder(&s, absolute[2]),
            (
                "offline" | "roads" | "grading" | "road_widths" | "surface" | "sea"
                | "gas_stations",
                Flag,
            ) => true,
            ("regional_poles", Text(s)) => {
                (1..=20).contains(&s.len())
                    && s.bytes().all(|c| c.is_ascii_lowercase() || c == b'-')
            }
            ("bridge_profile", Text(s)) => matches!(s.as_str(), "curve" | "legacy"),
            ("log_level", Whole(0..=50)) | ("blockcache_mb", Whole(0..=1_048_576)) => true,
            ("run", _) => true,
            _ => false,
        };
        (!valid).then_some(name)
    })
}

pub fn run_value(name: &str, value: Value, absolute: bool) -> bool {
    match value {
        Value::Null => true,
        Value::Text(s) => match name {
            "BNGE_PAGES_SESSION" => folder(&s, absolute),
            "BNGEARTH_CLIFF_CHOICES" => printable(&s, 4096),
            _ => {
                s.len() <= 200
                    && !matches!(s.as_str(), "." | "..")
                    && s.bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"_.:+-".contains(&b))
            }
        },
        _ => false,
    }
}

pub fn session(parent_matches: bool, name: &str) -> bool {
    parent_matches
        && (1..=80).contains(&name.len())
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

pub fn refusal(
    offline: bool,
    roads: bool,
    grading: bool,
    widths: bool,
    gas: bool,
    pages: Option<(bool, bool, bool)>,
) -> Option<&'static str> {
    if !offline {
        return Some("offline: this worker has no online start yet");
    }
    if !roads && (grading || widths || gas) {
        return Some("grading, road_widths and gas_stations need roads");
    }
    // Pages use an exact parent and two Unicode decimal fields. Output
    // sessions instead use the host's case folding and an ASCII basename.
    if let Some(parts) = pages {
        if parts != (true, true, true) {
            return Some("run: BNGE_PAGES_SESSION is not a folder of this cache");
        }
    }
    None
}

pub struct Startup {
    pub host_pid: u32,
    pub user: String,
    pub cache_mb: u32,
    pub bridge: String,
    pub netgate: String,
    pub run: Vec<(String, Option<String>)>,
}

pub struct Inherited {
    pub linux: bool,
    pub net_shared: bool,
    pub stage_share: bool,
    pub first_fanout: bool,
}

pub enum Edit {
    Default(&'static str, &'static str),
    Set(String, String),
    Remove(String),
}

pub fn environment(a: Startup, env: Inherited) -> Vec<Edit> {
    use Edit::*;
    let mut edits = vec![
        Default("OMP_NUM_THREADS", "1"),
        Default("OPENBLAS_NUM_THREADS", "1"),
    ];
    if env.linux {
        edits.push(Default("DISABLE_GAMESCOPE_WSI", "1"))
    }
    for key in [
        "BNGE_DEC_NS",
        "BNGE_MT_START_BINDINGS",
        "BNGE_MT_START_LIST",
    ] {
        edits.push(Remove(key.into()));
    }
    for (k, v) in a.run {
        edits.push(match v {
            Some(value) => Set(k, value),
            None => Remove(k),
        });
    }
    for (k, v) in [
        ("BNGE_GPU_OWNER", a.host_pid.to_string()),
        ("BNGE_USER_DIR", a.user),
        ("BNGE_BLOCKCACHE_MB", a.cache_mb.to_string()),
        ("BNE_BRIDGE_PROFILE", a.bridge),
        ("BNGEARTH_UPLOADS", "off".into()),
    ] {
        edits.push(Set(k.into(), v));
    }
    if !env.net_shared {
        edits.push(Set("BNGE_NET_SHARED".into(), a.netgate))
    }
    if !env.stage_share && !env.first_fanout {
        edits.push(Set("BNE_STAGE_SHARE".into(), "off".into()))
    }
    edits
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn session_component() {
        assert!(session(true, "A-b_9"));
        for bad in ["", ".", "..", "a.b", "a/b", "a\\b", "a\n", "é"] {
            assert!(!session(true, bad))
        }
        assert!(!session(false, "good"));
    }
    #[test]
    fn schema_order() {
        assert_eq!(
            invalid_header(std::array::from_fn(|_| Value::Invalid), [true; 3]),
            Some("v")
        );
        assert_eq!(
            invalid_header(
                std::array::from_fn(|k| if k == 0 { Value::Whole(1) } else { Value::Flag }),
                [true; 3]
            ),
            Some("app")
        );
    }
    #[test]
    fn null_is_distinct_from_empty() {
        assert!(run_value("BNGE_PAGES_SESSION", Value::Null, false));
        assert!(!run_value(
            "BNGE_PAGES_SESSION",
            Value::Text(String::new()),
            false
        ));
        assert!(run_value(
            "BNGE_PLAN_RUN",
            Value::Text(String::new()),
            false
        ));
        assert!(!run_value("BNGE_PLAN_RUN", Value::Text("..".into()), false));
    }
    #[test]
    fn first_worker_defaults() {
        let a = Startup {
            host_pid: 42,
            user: "/u".into(),
            cache_mb: 0,
            bridge: "curve".into(),
            netgate: "/c/netgate".into(),
            run: vec![],
        };
        let e = environment(
            a,
            Inherited {
                linux: true,
                net_shared: true,
                stage_share: false,
                first_fanout: true,
            },
        );
        assert!(matches!(e[2], Edit::Default("DISABLE_GAMESCOPE_WSI", "1")));
        assert!(matches!(e.last(),Some(Edit::Set(k,v)) if k=="BNGEARTH_UPLOADS" && v=="off"));
    }
}
