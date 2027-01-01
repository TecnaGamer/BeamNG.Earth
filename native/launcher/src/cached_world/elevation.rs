//! The developer option BNGEARTH_FETCH_ELEVATION: this server downloads
//! Mapterhorn's tiles of its release itself, as the Python server does.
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
use std::{ffi::OsString, io, path::Path, sync::Arc, time::Duration};

const OPTION: &str = "BNGEARTH_FETCH_ELEVATION";

/// The time to connect and for each read. As in the Python server for the
/// tile host. It gives the hosts of the regional archives 30 s: here a host
/// that hangs is given up earlier.
const PATIENCE: Duration = Duration::from_secs(20);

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

/// `cells`: whether the map cells are downloaded. The worker gets its elevation
/// from here only together with them.
pub(super) fn mode(
    plan: &Plan,
    get: impl Fn(&str) -> Option<OsString>,
    cells: Mode,
) -> io::Result<Mode> {
    let refuse = |why: String| Err(invalid(&why));
    if !asked(&get) {
        return Ok(Mode::Off);
    } else if get(OPTION).is_none_or(|v| v != "1") {
        return refuse(format!("{OPTION} must be 1 or 0"));
    } else if !cfg!(feature = "elevation-http") {
        return refuse(format!("{OPTION} needs a build with elevation-http"));
    }
    let set = |name| get(name).is_some_and(|v| !v.is_empty() && v != "0");
    let worker = set(jobs::PROGRAM);
    if worker && cells == Mode::Off {
        let name = jobs::PROGRAM;
        return refuse(format!(
            "choose either {name} or {OPTION}, or add BNGEARTH_FETCH_CELLS=1"
        ));
    }
    for name in [
        "BNGE_PINNED_DEM",
        "BNGE_ROAD_RELEASE",
        "BNGE_LIVE_WEATHER",
        "BNGE_SLOPE_ONLY",
        "BNGE_WORLDCOVER",
    ] {
        if set(name) {
            return refuse(format!("choose either {name} or {OPTION}"));
        }
    }
    archives(&get)?;
    if matches!(plan.get("--offline"), Some(Value::Boolean(true))) {
        return Ok(Mode::Disk);
    }
    let mut fits = matches!(plan.get("--imagery"), Some(Value::Imagery(None)));
    for (flag, value, by_worker) in [
        ("--weather", "off", false),
        ("--surface", "off", true),
        ("--airports", "off", false),
        ("--near-visual", "terrain", false),
        ("--roads", "off", true),
        ("--grading", "off", true),
    ] {
        fits &= text(plan, flag)? == value || worker && by_worker;
    }
    if !fits && worker {
        return refuse(format!("{OPTION} needs --weather off --imagery off --airports off --near-visual terrain, or --offline"));
    }
    if !fits {
        return refuse(format!("{OPTION} needs --weather off --imagery off --surface off --airports off --near-visual terrain --roads off --grading off, or --offline"));
    }
    Ok(Mode::Download)
}

/// Two settings of the Python server for the regional archives. It has another
/// source without them, and reads their bindings from any address or file.
fn archives(get: impl Fn(&str) -> Option<OsString>) -> io::Result<()> {
    if get("BNGE_DEM_ARCHIVES").is_some_and(|v| v == "0") {
        let why = "this server has no other source of regional lidar";
        return Err(invalid(&format!("BNGE_DEM_ARCHIVES=0: {why}")));
    } else if get("BNGE_MT_BINDINGS").is_some_and(|v| !v.is_empty()) {
        let why = "this server reads archives.json only from BNGE_CDN_BASE";
        return Err(invalid(&format!("BNGE_MT_BINDINGS: {why}")));
    }
    Ok(())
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

/// The session's jobs can ask for elevation, too, if this server downloads it.
/// `env`: what the worker is told. It reads the release that was chosen here.
pub(super) fn for_worker(mode: Mode, release: &str, env: &mut Vec<(&'static str, String)>) {
    if mode != Mode::Off {
        let asks = if mode == Mode::Download { "1" } else { "0" };
        env.push(("BNGE_DEM_CDN", release.to_owned()));
        env.push(("BNGEARTH_ASK_ELEVATION", asks.to_owned()));
        // It asks this server only, and its start fails with a host that has a port.
        env.push(("BNGE_CDN_BASE", super::cells::TILES.to_owned()));
    }
}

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
        let base = env("BNGE_CDN_BASE").unwrap_or_else(|| super::cells::TILES.into());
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

/// The host's name for the log, and the way to the tile host.
fn connect(base: &str) -> io::Result<(String, Arc<dyn Transport>)> {
    connect_to("BNGE_CDN_BASE", base, PATIENCE)
}

#[cfg(not(feature = "elevation-http"))]
pub(super) fn connect_to(
    name: &str,
    _: &str,
    _: Duration,
) -> io::Result<(String, Arc<dyn Transport>)> {
    Err(invalid(name))
}

#[cfg(feature = "elevation-http")]
pub(super) use web::connect_to;

#[cfg(feature = "elevation-http")]
mod web {
    use super::{invalid, io, Arc, Transport};
    use earth_world_host::elevation::fetch::{Answer, Lost, Part};
    use std::{
        io::{ErrorKind, Read},
        ops::Range,
        time::{Duration, Instant},
    };
    use ureq::{
        http::{Response, Uri},
        Agent, Body, Error,
    };

    /// A body may take this time, and a second more for each SLOWEST bytes that
    /// have come: 532 s for the longest range of 4 MiB, but little over 20 s if a
    /// host sends a byte now and then. Python has no such limit. Here six threads
    /// read the archives for everybody, and such a host would hold them all.
    const GRACE: Duration = Duration::from_secs(20);
    const SLOWEST: f64 = 8192.;

    /// The agent, and the GRACE.
    struct Web(Agent, Duration);

    /// The host's name for the log, and the way to it. `name` is the setting
    /// with the address, `patience` the time to connect and for each read.
    pub(in super::super) fn connect_to(
        name: &str,
        base: &str,
        patience: Duration,
    ) -> io::Result<(String, Arc<dyn Transport>)> {
        let (host, local) = place(base)
            .ok_or_else(|| invalid(&format!("{name} needs https, or http to this computer")))?;
        let patience = Some(patience);
        let config = super::super::http::config()
            .https_only(!local)
            .accept("")
            .accept_encoding("identity")
            .timeout_resolve(patience)
            .timeout_connect(patience)
            .timeout_recv_response(patience)
            .timeout_per_read(patience)
            // A slow line may take long for a pack. Too slow a body ends
            // earlier (GRACE). This is the limit for everything else.
            .timeout_global(Some(Duration::from_secs(600)));
        Ok((host, Arc::new(Web(config.build().new_agent(), GRACE))))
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

    /// The whole body, unless it comes too slowly.
    fn whole(mut body: impl Read, grace: Duration) -> Result<Vec<u8>, Lost> {
        let (start, mut got, mut piece) = (Instant::now(), Vec::new(), [0; 1 << 14]);
        loop {
            match body.read(&mut piece) {
                Ok(0) => return Ok(got),
                Ok(n) => got.extend_from_slice(&piece[..n]),
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => return Err(cause(e.into())),
            }
            if start.elapsed() > grace + Duration::from_secs_f64(got.len() as f64 / SLOWEST) {
                return Err(Lost::Io("too slow".into()));
            }
        }
    }

    /// Without a limit the body stays unread, and the connection ends.
    fn read(
        mut response: Response<Body>,
        limit: Option<u64>,
        grace: Duration,
    ) -> Result<Part, Lost> {
        let header = |name| {
            let value = response.headers().get(name)?;
            Some(String::from_utf8_lossy(value.as_bytes()).into_owned())
        };
        // ureq has unpacked gzip already. We asked for none at all.
        let plain = |coding: String| coding.eq_ignore_ascii_case("identity");
        let packed = !header("content-encoding").is_none_or(plain);
        let (retry_after, content_type) = (header("retry-after"), header("content-type"));
        let (etag, content_range) = (header("etag"), header("content-range"));
        let body = match limit {
            Some(_) if packed => return Err(Lost::Io("unknown compression".into())),
            Some(limit) => {
                let body = response.body_mut().with_config().limit(limit);
                whole(body.reader(), grace)?
            }
            None => Vec::new(),
        };
        let answer = Answer {
            retry_after,
            content_type: content_type.unwrap_or_default(),
            body,
            status: response.status().as_u16(),
        };
        Ok(Part {
            answer,
            etag,
            content_range,
        })
    }

    impl Transport for Web {
        fn get(&self, url: &str, limit: usize) -> Result<Answer, Lost> {
            let response = self.0.get(url).call().map_err(cause)?;
            Ok(read(response, Some(limit as u64), self.1)?.answer)
        }

        fn range(&self, url: &str, bytes: Range<u64>, if_match: &str) -> Result<Part, Lost> {
            let last = bytes.end.saturating_sub(1);
            let mut request = self.0.get(url);
            if !if_match.is_empty() {
                request = request.header("If-Match", if_match);
            }
            let request = request.header("Range", format!("bytes={}-{last}", bytes.start));
            let response = request.call().map_err(cause)?;
            // Any other answer can bring the whole file.
            let part = response.status().as_u16() == 206;
            read(
                response,
                part.then(|| bytes.end.saturating_sub(bytes.start)),
                self.1,
            )
        }
    }

    #[cfg(test)]
    mod tests {
        use super::{super::connect, *};
        use std::{
            io::{BufRead, BufReader, Write},
            net::TcpListener,
            thread,
            time::Instant,
        };

        /// Asks for bytes 5 to 8 of a file. The host sends `head`, then `body` once
        /// or until the client leaves. The answer and the lines of the request.
        fn ask(
            head: &'static str,
            body: &'static [u8],
            endless: bool,
        ) -> (Result<Part, Lost>, Vec<String>) {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let base = format!("http://{}", listener.local_addr().unwrap());
            let host = thread::spawn(move || {
                let mut stream = listener.accept().unwrap().0;
                let lines = BufReader::new(stream.try_clone().unwrap()).lines();
                let lines = lines.map_while(Result::ok).take_while(|l| !l.is_empty());
                let lines = lines.collect();
                let _ = write!(stream, "HTTP/1.1 {head}\r\n\r\n");
                let mut sent = stream.write_all(body);
                while endless && sent.is_ok() {
                    sent = stream.write_all(body);
                }
                lines
            });
            let web = connect(&base).unwrap().1;
            let part = web.range(&format!("{base}/a/6-1-1.pmtiles"), 5..9, "\"x-1\"");
            drop(web);
            (part, host.join().unwrap())
        }

        const GOOD: &str = "206 Partial Content\r\nContent-Length: 4\r\nETag: \"x-1\"\r\n\
            Content-Range: bytes 5-8/299";

        #[test]
        fn a_range_names_its_bytes_and_its_file() {
            let (part, lines) = ask(GOOD, b"abcd", false);
            let part = part.ok().unwrap();
            assert_eq!(
                (part.answer.status, &part.answer.body[..]),
                (206, &b"abcd"[..])
            );
            assert_eq!(part.etag.as_deref(), Some("\"x-1\""));
            assert_eq!(part.content_range.as_deref(), Some("bytes 5-8/299"));
            assert_eq!(lines[0], "GET /a/6-1-1.pmtiles HTTP/1.1");
            let named = |name: &str| -> Vec<&str> {
                let lines = lines.iter().filter_map(|line| line.split_once(": "));
                let own = lines.filter(|line| line.0.eq_ignore_ascii_case(name));
                own.map(|line| line.1).collect()
            };
            assert_eq!(named("range"), ["bytes=5-8"]);
            assert_eq!(named("if-match"), ["\"x-1\""]);
            assert_eq!(named("accept-encoding"), ["identity"]);
        }

        #[test]
        fn a_whole_file_is_not_read_instead_of_a_range() {
            const MANY: &[u8] = &[7; 1 << 16];
            let start = Instant::now();
            for head in [
                "200 OK\r\nETag: \"x-1\"",
                "200 OK\r\nContent-Length: 615000000000",
                "412 Precondition Failed\r\nContent-Length: 615000000000",
                // Nobody unpacks what is not read.
                "412 Precondition Failed\r\nContent-Encoding: br",
            ] {
                let answer = ask(head, MANY, true).0.ok().unwrap().answer;
                assert_eq!(answer.status.to_string(), head[..3]);
                assert!(answer.body.is_empty());
            }
            // Four bytes were asked for.
            for head in ["206 OK", "206 OK\r\nContent-Length: 5"] {
                assert!(matches!(ask(head, MANY, true).0, Err(Lost::TooLarge)));
            }
            let packed = "206 OK\r\nContent-Encoding: br\r\nContent-Length: 4";
            for (head, body) in [(GOOD, &b"abc"[..]), (packed, b"abcd")] {
                assert!(matches!(ask(head, body, false).0, Err(Lost::Io(_))));
            }
            assert!(start.elapsed() < Duration::from_secs(10));
        }

        #[test]
        fn a_host_that_sends_a_byte_now_and_then_is_given_up() {
            // The host sends a pack, then a range, each in 400 pieces with
            // 5 ms between them. The grace is 0.2 s here.
            let ask = |piece: &'static [u8]| {
                let listener = TcpListener::bind("127.0.0.1:0").unwrap();
                let url = format!("http://{}/a", listener.local_addr().unwrap());
                let host = thread::spawn(move || {
                    for stream in listener.incoming().take(2) {
                        let mut stream = stream.unwrap();
                        let lines = BufReader::new(stream.try_clone().unwrap()).lines();
                        let lines = lines.map_while(Result::ok);
                        lines.take_while(|l| !l.is_empty()).for_each(drop);
                        let length = 400 * piece.len();
                        let head = format!("HTTP/1.1 206 OK\r\nContent-Length: {length}\r\n\r\n");
                        let mut sent = stream.write_all(head.as_bytes());
                        for _ in 0..400 {
                            thread::sleep(Duration::from_millis(5));
                            sent = sent.and_then(|()| stream.write_all(piece));
                            if sent.is_err() {
                                break;
                            }
                        }
                    }
                });
                let agent = super::super::super::http::config().https_only(false);
                let web = Web(agent.build().new_agent(), Duration::from_millis(200));
                let length = 400 * piece.len();
                let pack = web.get(&url, length);
                let range = web.range(&url, 0..length as u64, "\"x-1\"");
                host.join().unwrap();
                [pack, range.map(|part| part.answer)]
            };
            let start = Instant::now();
            for answer in ask(b"x") {
                assert!(matches!(answer, Err(Lost::Io(cause)) if cause == "too slow"));
            }
            // All pieces of both would take four.
            assert!(start.elapsed() < Duration::from_secs(3));
            // Ten times the grace, but fast enough.
            for answer in ask(&[7; 1 << 14]) {
                assert_eq!(answer.ok().unwrap().body.len(), 400 << 14);
            }
        }
    }
}

#[cfg(test)]
#[test]
fn a_worker_is_told_the_release_and_whether_to_ask() {
    for (mode, want) in [
        (Mode::Off, None),
        (Mode::Disk, Some("0")),
        (Mode::Download, Some("1")),
    ] {
        let mut env = Vec::new();
        for_worker(mode, "0.0.13", &mut env);
        let want: Vec<_> = want.map_or(vec![], |asks| {
            vec![
                ("BNGE_DEM_CDN", "0.0.13".to_owned()),
                ("BNGEARTH_ASK_ELEVATION", asks.to_owned()),
                ("BNGE_CDN_BASE", "https://tiles.tgforever.net".to_owned()),
            ]
        });
        assert_eq!(env, want);
    }
}

#[test]
fn settings_of_the_archives_that_python_alone_follows_are_refused() {
    let set = |name: &str, value: &str| {
        let result = archives(|key| (key == name).then(|| value.into()));
        result.map_err(|e| e.to_string())
    };
    for (name, value) in [
        ("BNGE_DEM_ARCHIVES", "1"),
        ("BNGE_DEM_ARCHIVES", ""),
        ("BNGE_MT_BINDINGS", ""),
    ] {
        assert_eq!(set(name, value), Ok(()));
    }
    for (name, value) in [
        ("BNGE_DEM_ARCHIVES", "0"),
        ("BNGE_MT_BINDINGS", "https://a.example/b.json"),
        ("BNGE_MT_BINDINGS", "0"), // a file with this name
    ] {
        assert!(set(name, value).unwrap_err().contains(name), "{value}");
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
