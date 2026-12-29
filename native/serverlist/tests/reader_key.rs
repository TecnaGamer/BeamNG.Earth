//! The reports' read-only key against the built collector: what it opens, what stays closed, the hourly limit, the
//! version cut-off and the log. Made-up data in a temporary folder; nothing leaves the machine (a fresh empty country table: no download).

use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const MAIN: &str = "made-up-main-token-0123456789";
const READER: &str = "made-up-reader-key-0123456789-abcdef";
const INSTALL: &str = "0123456789abcdef0123456789abcdef";
const NOTE: &str = "a made-up note";

struct Collector {
    child: Child,
    base: String,
    dir: PathBuf,
    log: Arc<Mutex<Vec<String>>>,
}

impl Drop for Collector {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn start(tag: &str, main: Option<&str>, reader: Option<&str>) -> Collector {
    start_from(tag, main, reader, None)
}

fn start_from(tag: &str, main: Option<&str>, reader: Option<&str>, from: Option<&str>) -> Collector {
    let dir = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(format!("reader-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let geo = dir.join("geo.csv.gz");
    let mut gz = flate2::write::GzEncoder::new(std::fs::File::create(&geo).unwrap(), flate2::Compression::default());
    gz.write_all(b"").unwrap();
    gz.finish().unwrap();
    let port = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_bnge-serverlist"));
    for k in ["BNGE_TELEMETRY_TOKEN", "BNGE_REPORTS_READ_TOKEN", "BNGE_REPORTS_READ_FROM_VERSION", "BNGE_TUNNEL_ADDR",
              "BNGE_AERIAL_SPOOL"] {
        cmd.env_remove(k);
    }
    cmd.env("BNGE_LIST_ADDR", format!("127.0.0.1:{port}")).env("BNGE_LIST_GEOIP", &geo)
        .env("BNGE_TELEMETRY_DIR", dir.join("telemetry")).env("BNGE_REPORTS_DIR", dir.join("reports"));
    if let Some(t) = main {
        cmd.env("BNGE_TELEMETRY_TOKEN", t);
    }
    if let Some(t) = reader {
        cmd.env("BNGE_REPORTS_READ_TOKEN", t);
    }
    if let Some(v) = from {
        cmd.env("BNGE_REPORTS_READ_FROM_VERSION", v);
    }
    let mut child = cmd.stderr(Stdio::piped()).stdout(Stdio::null()).spawn().unwrap();
    let log = Arc::new(Mutex::new(Vec::new()));
    let (keep, err) = (log.clone(), child.stderr.take().unwrap());
    std::thread::spawn(move || {
        for l in BufReader::new(err).lines().map_while(Result::ok) {
            keep.lock().unwrap().push(l);
        }
    });
    let c = Collector { child, base: format!("http://127.0.0.1:{port}"), dir, log };
    for _ in 0..200 {
        if std::net::TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return c;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("the collector did not start: {:?}", c.log.lock().unwrap());
}

impl Collector {
    fn ask(&self, method: &str, path: &str, key: Option<&str>, body: &str) -> (u16, String) {
        let mut r = ureq::request(method, &format!("{}{path}", self.base)).timeout(Duration::from_secs(20));
        if let Some(k) = key {
            r = r.set("Authorization", &format!("Bearer {k}"));
        }
        let res = if body.is_empty() { r.call() } else { r.set("Content-Type", "application/json").send_string(body) };
        match res {
            Ok(r) | Err(ureq::Error::Status(_, r)) => {
                let code = r.status();
                let mut s = String::new();
                r.into_reader().read_to_string(&mut s).unwrap();
                (code, s)
            }
            Err(e) => panic!("{method} {path}: {e}"),
        }
    }

    fn send(&self) -> String {
        self.send_as("1.0.0")
    }

    /// A report made and sent with app version v.
    fn send_as(&self, v: &str) -> String {
        let body = format!(r#"{{"install": "{INSTALL}", "v": "{v}", "report": {{"kind": "bug", "title": "made up", "note": "{NOTE}"}},
                              "server": {{"build": {{"app": "{v}"}}}}}}"#);
        let (code, answer) = self.ask("POST", "/report", None, &body);
        assert_eq!(code, 200, "{answer}");
        answer.split("\"id\":\"").nth(1).unwrap()[..9].to_string()
    }

    /// The log once it holds n read lines (the reader thread may lag behind the answers).
    fn reads(&self, n: usize) -> Vec<String> {
        for _ in 0..100 {
            let l: Vec<String> = self.log.lock().unwrap().iter().filter(|l| l.starts_with("reports: read ")).cloned().collect();
            if l.len() >= n {
                return l;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        panic!("under {n} read lines: {:?}", self.log.lock().unwrap());
    }

    /// Whether the log gets a line with this text (written by the server's own thread, maybe after its first answer).
    fn logged(&self, text: &str) -> bool {
        for _ in 0..100 {
            if self.log.lock().unwrap().iter().any(|l| l.contains(text)) {
                return true;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        false
    }
}

#[test]
fn the_reader_opens_the_reports_and_nothing_else() {
    let c = start("scope", Some(MAIN), Some(READER));
    let id = c.send();
    let report = format!("/reports/{id}/report.json");
    for key in [MAIN, READER] {
        let (code, list) = c.ask("GET", "/reports/list", Some(key), "");
        assert!(code == 200 && list.contains(&id.replace('-', "")), "{code} {list}");
        let (code, text) = c.ask("GET", &report, Some(key), "");
        assert!(code == 200 && text.contains(NOTE), "{code} {text}");
    }
    assert_eq!(c.ask("GET", "/stats/private", Some(MAIN), "").0, 200);
    // the private statistics, writes, other names and paths under /reports: closed to the reader
    assert_eq!(c.ask("GET", "/stats/private", Some(READER), "").0, 401);
    for method in ["POST", "PUT", "DELETE", "PATCH", "HEAD"] {
        for path in ["/reports/list", report.as_str()] {
            assert_eq!(c.ask(method, path, Some(READER), "").0, 401, "{method} {path}");
        }
        assert_eq!(c.ask(method, "/stats/private", Some(READER), "").0, 404, "{method}");
    }
    for path in ["/reports", "/reports/", "/reports/x", "/reports/list/", "/reports/ABCD-EFGH/report.json", "/private",
                 "/admin", "/report", "/telemetry", "/announce", "/aerial/request"] {
        assert_eq!(c.ask("GET", path, Some(READER), "").0, 404, "{path}");
    }
    for file in ["", "meta", "../meta.json", "..%2Fmeta.json", "screenshot.jpg"] {
        assert_eq!(c.ask("GET", &format!("/reports/{id}/{file}"), Some(READER), "").0, 404, "{file}");
    }
    // a repeated prefix opens nothing (it once opened the file and left the log line without its id)
    for key in [MAIN, READER] {
        for path in [format!("/reports/{report}"), format!("/reports//reports/{report}"), format!("/reports{report}"),
                     format!("//reports/{id}/report.json")] {
            let (code, text) = c.ask("GET", &path, Some(key), "");
            assert!(code == 404 && !text.contains(NOTE), "{path}: {code} {text}");
        }
    }
    // the public endpoints answer the same with the key as without: a write is refused alike
    for path in ["/report", "/telemetry", "/announce", "/aerial/request"] {
        assert_eq!(c.ask("POST", path, Some(READER), "{}"), c.ask("POST", path, None, "{}"), "{path}");
    }
    // no key, a wrong one, a cut one
    for key in [None, Some("x"), Some(&READER[1..]), Some(&READER[..READER.len() - 1]), Some(&MAIN[1..])] {
        for path in ["/reports/list", report.as_str(), "/stats/private"] {
            assert_eq!(c.ask("GET", path, key, "").0, 401, "{path}");
        }
    }
    // the log: one line per read with either key, no key and nothing of a report's contents
    let reads = c.reads(4);
    assert!(reads.iter().any(|l| l.ends_with("key=main list 200")), "{reads:?}");
    assert!(reads.iter().any(|l| l.ends_with(&format!("key=reader {id} report.json 200"))), "{reads:?}");
    assert!(!reads.iter().any(|l| l.contains(" ? ") && l.ends_with(" 200")), "every file served is named: {reads:?}");
    let all = c.log.lock().unwrap().join("\n");
    assert!(!all.contains(MAIN) && !all.contains(READER) && !all.contains(NOTE) && !all.contains(INSTALL), "{all}");
}

#[test]
fn the_readers_hourly_limit() {
    let c = start("limit", Some(MAIN), Some(READER));
    for i in 0..300 {
        assert_eq!(c.ask("GET", "/reports/list?limit=1", Some(READER), "").0, 200, "read {i}");
    }
    let r = ureq::get(&format!("{}/reports/list", c.base)).set("Authorization", &format!("Bearer {READER}")).call();
    let Err(ureq::Error::Status(429, r)) = r else { panic!("not refused: {r:?}") };
    assert!((1..=3600).contains(&r.header("Retry-After").unwrap().parse::<u32>().unwrap()));
    assert_eq!(c.ask("GET", "/reports/list", Some(MAIN), "").0, 200, "the main token has no such limit");
    assert_eq!(c.reads(301).len(), 301, "one line per read");
}

#[test]
fn the_version_cut_off() {
    let c = start_from("cutoff", Some(MAIN), Some(READER), Some("1.12.0-beta"));
    let (old, new) = (c.send_as("1.11.6-beta.dev.780"), c.send_as("1.12.0-beta.dev.801"));
    let plain = |id: &str| id.replace('-', "");
    let (code, list) = c.ask("GET", "/reports/list", Some(READER), "");
    assert!(code == 200 && list.contains(&plain(&new)) && !list.contains(&plain(&old)) && list.contains("\"total\":1"), "{list}");
    let file = |id: &str, key: &str| c.ask("GET", &format!("/reports/{id}/report.json"), Some(key), "");
    assert_eq!(file(&new, READER).0, 200);
    assert_eq!(file(&old, READER), file("0000-0000", READER), "as a report that never was");
    assert_eq!((file(&old, READER).0, file(&old, MAIN).0), (404, 200));
    assert!(c.ask("GET", "/reports/list", Some(MAIN), "").1.contains("\"total\":2"));
    drop(c);
    // a value that is no version: the read key stays off, the main one works
    for bad in ["1.12", "next", ""] {
        let c = start_from("cutoff-bad", Some(MAIN), Some(READER), Some(bad));
        assert_eq!(c.ask("GET", "/reports/list", Some(READER), "").0, 401, "{bad:?}");
        assert_eq!(c.ask("GET", "/reports/list", Some(MAIN), "").0, 200);
        assert!(c.logged("BNGE_REPORTS_READ_FROM_VERSION is not a version"));
    }
}

#[test]
fn unset_short_or_equal_keys_stay_closed() {
    let c = start("unset", None, None);
    for path in ["/reports/list", "/reports/ABCD-EFGH/report.json", "/stats/private"] {
        for key in [None, Some(READER), Some("")] {
            assert_eq!(c.ask("GET", path, key, "").0, 404, "{path}");
        }
    }
    drop(c);
    let c = start("main-only", Some(MAIN), None);
    assert_eq!(c.ask("GET", "/reports/list", Some(READER), "").0, 401);
    assert_eq!(c.ask("GET", "/reports/list", Some(MAIN), "").0, 200);
    drop(c);
    let c = start("short", Some(MAIN), Some(&READER[..31]));
    assert_eq!(c.ask("GET", "/reports/list", Some(&READER[..31]), "").0, 401);
    assert!(c.logged("BNGE_REPORTS_READ_TOKEN refused"));
    drop(c);
    // the same key for both: the main one, with no read key beside it
    let c = start("equal", Some(READER), Some(READER));
    assert_eq!(c.ask("GET", "/stats/private", Some(READER), "").0, 200);
    assert!(c.logged("the same as BNGE_TELEMETRY_TOKEN"));
    drop(c);
    // the read key alone: the reports, and no private statistics
    let c = start("alone", None, Some(READER));
    assert_eq!(c.ask("GET", "/reports/list", Some(READER), "").0, 200);
    assert_eq!(c.ask("GET", "/stats/private", Some(READER), "").0, 404);
}
