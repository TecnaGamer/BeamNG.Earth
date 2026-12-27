//! The developer option BNGEARTH_FETCH_ELEVATION: this server downloads the
//! Mapterhorn zoom 0-12 packs of its release itself, as the Python server does.
use super::{
    invalid,
    layout::{self, Layout},
    text,
};
use earth_world::{server_flags::Value, startup::Plan};
use earth_world_host::{
    elevation::{
        aside::Aside,
        fetch::{Config, Packs, Transport},
        mirror::{Roots, Supply},
    },
    jobs,
};
use std::{ffi::OsString, io, path::Path, sync::Arc};

const OPTION: &str = "BNGEARTH_FETCH_ELEVATION";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Mode {
    /// Without the option: only what is on disk and recorded there.
    Off,
    /// With --offline: the file list on disk is evidence, too. No request.
    Disk,
    Download,
}

/// The option is there. `mode` says whether it is right.
pub(crate) fn asked(get: impl Fn(&str) -> Option<OsString>) -> bool {
    get(OPTION).is_some_and(|v| !v.is_empty() && v != "0")
}

pub(super) fn mode(plan: &Plan, get: impl Fn(&str) -> Option<OsString>) -> io::Result<Mode> {
    let refuse = |why: String| Err(invalid(&why));
    if !asked(&get) {
        return Ok(Mode::Off);
    } else if get(OPTION).is_none_or(|v| v != "1") {
        return refuse(format!("{OPTION} must be 1 or 0"));
    } else if !cfg!(feature = "elevation-http") {
        return refuse(format!("{OPTION} needs a build with elevation-http"));
    }
    for name in [
        "BNGE_PINNED_DEM",
        jobs::PROGRAM,
        "BNGE_ROAD_RELEASE",
        "BNGE_LIVE_WEATHER",
        "BNGE_SLOPE_ONLY",
        "BNGE_WORLDCOVER",
    ] {
        if get(name).is_some_and(|v| !v.is_empty() && v != "0") {
            return refuse(format!("choose either {name} or {OPTION}"));
        }
    }
    if matches!(plan.get("--offline"), Some(Value::Boolean(true))) {
        return Ok(Mode::Disk);
    }
    let mut fits = matches!(plan.get("--imagery"), Some(Value::Imagery(None)));
    for (flag, value) in [
        ("--weather", "off"),
        ("--surface", "off"),
        ("--airports", "off"),
        ("--near-visual", "terrain"),
        ("--roads", "off"),
        ("--grading", "off"),
    ] {
        fits &= text(plan, flag)? == value;
    }
    if !fits {
        return refuse(format!("{OPTION} needs --weather off --imagery off --surface off --airports off --near-visual terrain --roads off --grading off, or --offline"));
    }
    Ok(Mode::Download)
}

/// The folders of the session, and what brings the tiles that they lack.
#[derive(Clone)]
pub(super) struct Supplied {
    layout: Layout,
    supply: Option<Arc<dyn Supply>>,
}

impl Supplied {
    /// The same for ground questions. With a supply they need places, because
    /// more of them can be on their way than may read at once.
    pub(super) fn aside(mut self, places: usize) -> (Self, Option<Arc<Aside>>) {
        let supply = self.supply.take();
        let aside = supply.map(|supply| Arc::new(Aside::new(supply, places)));
        self.supply = aside.clone().map(|aside| aside as _);
        (self, aside)
    }
}

impl Roots for Supplied {
    fn directory(&self, zoom: u32, x: i64, y: i64) -> &Path {
        self.layout.directory(zoom, x, y)
    }
    fn survey_rounds(&self, x: i64, y: i64) -> Option<u8> {
        self.layout.survey_rounds(x, y)
    }
    fn lidar12(&self, x: i64, y: i64) -> Option<bool> {
        self.layout.lidar12(x, y)
    }
    fn probe_radius(&self, y: i64) -> Option<u8> {
        self.layout.probe_radius(y)
    }
    fn raw_directory(&self, zoom: u32, x: i64, y: i64) -> Option<&Path> {
        self.layout.raw_directory(zoom, x, y)
    }
    fn supply(&self) -> Option<&Arc<dyn Supply>> {
        self.supply.as_ref()
    }
}

/// The packs, to stop them, and the mode for the line that says that the server
/// is ready.
type Download = (Arc<Packs>, String);

pub(super) fn open(
    cache: &Path,
    mode: Mode,
    env: impl Fn(&str) -> Option<OsString>,
) -> io::Result<(Supplied, Option<Download>)> {
    let layout = Layout::resolve_with(cache, &env, mode == Mode::Download)?;
    if mode == Mode::Off {
        let supply = None;
        return Ok((Supplied { layout, supply }, None));
    }
    let mut config = Config {
        cache: std::path::absolute(cache)?,
        base: String::new(),
        release: layout::release(cache, &env)?,
    };
    let (mut transport, mut says) = (None, "OFFLINE".to_owned());
    if mode == Mode::Download {
        let base = env("BNGE_CDN_BASE").unwrap_or_else(|| "https://tiles.tgforever.net".into());
        config.base = base.into_string().map_err(|_| invalid("BNGE_CDN_BASE"))?;
        let (host, web) = connect(&config.base)?;
        says = format!("ELEVATION via {host}");
        transport = Some(web);
    }
    let packs = Packs::new(config, transport)
        .map_err(|e| invalid(&format!("--cache-dir cannot be written: {e}")))?;
    let supply = Some(packs.clone() as _);
    Ok((Supplied { layout, supply }, Some((packs, says))))
}

#[cfg(not(feature = "elevation-http"))]
fn connect(_: &str) -> io::Result<(String, Arc<dyn Transport>)> {
    Err(invalid(OPTION))
}

#[cfg(feature = "elevation-http")]
use web::connect;

#[cfg(feature = "elevation-http")]
mod web {
    use super::{invalid, io, Arc, Transport};
    use earth_world_host::elevation::fetch::{Answer, Lost};
    use std::time::Duration;
    use ureq::{http::Uri, Agent, Error};

    /// The time to connect and for each read, as in the Python server.
    const PATIENCE: Option<Duration> = Some(Duration::from_secs(20));

    struct Web(Agent);

    /// The host's name for the log, and the way to it.
    pub(super) fn connect(base: &str) -> io::Result<(String, Arc<dyn Transport>)> {
        let (host, local) = place(base)
            .ok_or_else(|| invalid("BNGE_CDN_BASE needs https, or http to this computer"))?;
        let config = super::super::http::config()
            .https_only(!local)
            .accept("")
            .accept_encoding("identity")
            .timeout_resolve(PATIENCE)
            .timeout_connect(PATIENCE)
            .timeout_recv_response(PATIENCE)
            .timeout_per_read(PATIENCE)
            // A slow line may take long for a pack. This only ends a host
            // that sends a few bytes again and again.
            .timeout_global(Some(Duration::from_secs(600)));
        Ok((host, Arc::new(Web(config.build().new_agent()))))
    }

    /// The host, and whether it is this computer over plain http.
    fn place(base: &str) -> Option<(String, bool)> {
        let uri: Uri = base.parse().ok()?;
        let host = uri.host().filter(|host| !host.is_empty())?;
        let own = matches!(host, "127.0.0.1" | "localhost" | "[::1]");
        let plain = uri.scheme_str() == Some("http");
        let whole = !base.contains(['?', '#', '@']);
        let right = whole && (uri.scheme_str() == Some("https") || plain && own);
        right.then(|| (host.to_owned(), plain))
    }

    /// For the log: no address and no path.
    fn cause(e: Error) -> Lost {
        Lost::Io(match e {
            Error::BodyExceedsLimit(_) => return Lost::TooLarge,
            Error::Timeout(_) => "timed out".into(),
            Error::HostNotFound => "host not found".into(),
            Error::Io(e) => e.kind().to_string(),
            Error::Tls(_) | Error::Rustls(_) => "no secure connection".into(),
            _ => "no valid answer".into(),
        })
    }

    impl Transport for Web {
        fn get(&self, url: &str, limit: usize) -> Result<Answer, Lost> {
            let mut response = self.0.get(url).call().map_err(cause)?;
            let header = |name| {
                let value = response.headers().get(name)?;
                Some(String::from_utf8_lossy(value.as_bytes()).into_owned())
            };
            // ureq has unpacked gzip already. We asked for none at all.
            if header("content-encoding").is_some_and(|v| !v.eq_ignore_ascii_case("identity")) {
                return Err(Lost::Io("unknown compression".into()));
            }
            let (retry_after, content_type) = (header("retry-after"), header("content-type"));
            let body = response.body_mut().with_config().limit(limit as u64);
            Ok(Answer {
                retry_after,
                content_type: content_type.unwrap_or_default(),
                body: body.read_to_vec().map_err(cause)?,
                status: response.status().as_u16(),
            })
        }
    }
}

#[cfg(all(test, feature = "elevation-http"))]
#[test]
fn plain_http_is_for_this_computer_only() {
    for own in [
        "http://localhost:8080/x",
        "http://[::1]:8080",
        "HTTPS://t.example",
    ] {
        assert!(connect(own).is_ok(), "{own}");
    }
    for other in [
        "http://localhost.example",
        "http://127.0.0.2",
        "file:///x",
        "https://",
        "",
    ] {
        assert!(connect(other).is_err(), "{other}");
    }
}
