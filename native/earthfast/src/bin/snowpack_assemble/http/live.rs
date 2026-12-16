//! Public-source CI transport. The CI run gives all workers the same cache root.
use super::{load, request_id, save};
use crate::snowpack_inputs::{Method, Request, Response, Transport};
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read};
use std::os::fd::AsRawFd;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const GIBS: &str = "gibs.earthdata.nasa.gov";
pub(super) const GIBS_URL: &str = "https://gibs.earthdata.nasa.gov/";
const HOSTS: [&str; 3] = [
    "noaa-gfs-bdp-pds.s3.amazonaws.com",
    "noaadata.apps.nsidc.org",
    GIBS,
];
const GAP: Duration = Duration::from_millis(250);
const USER_AGENT: &str =
    "BeamNG.Earth/1.0 (snowpack CI; https://github.com/TecnaGamer/BeamNG.Earth)";

pub struct Live {
    root: PathBuf,
    cache_day: u64,
    #[cfg(test)]
    fake_server: Option<PathBuf>,
}

impl Live {
    pub fn new(root: &Path) -> Result<Self, String> {
        fs::create_dir_all(root).map_err(|e| e.to_string())?;
        let _lane = lock(&root.join("gibs.lock"))?;
        let cache_day = utc_day()?;
        prune(root, cache_day).map_err(|e| e.to_string())?;
        Ok(Self {
            root: root.into(),
            cache_day,
            #[cfg(test)]
            fake_server: None,
        })
    }

    fn exchange(&self, req: &Request) -> Result<Response, String> {
        let mut curl = Command::new("/usr/bin/curl");
        #[cfg(test)]
        if let Some(script) = &self.fake_server {
            curl = Command::new("/bin/sh");
            curl.arg(script).arg(script.parent().unwrap());
        }
        let mut child = configure(&mut curl, req)
            .arg("--")
            .arg(&req.url)
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| format!("start curl: {e}"))?;
        let mut stream = BufReader::new(child.stdout.take().unwrap());
        let response = response(&mut stream, req);
        if response.is_err() {
            let _ = child.kill();
        }
        let status = child.wait().map_err(|e| format!("wait for curl: {e}"))?;
        let response = response.map_err(|e| format!("{}: {e}", req.url))?;
        if !status.success() {
            return Err(format!("{}: curl {status}", req.url));
        }
        Ok(response)
    }
}

impl Transport for Live {
    fn handles_gibs_pacing(&self) -> bool {
        true
    }

    fn send(&mut self, req: &Request) -> Result<Response, String> {
        if validate(req)? != GIBS {
            return self.exchange(req);
        }
        let _lane = lock(&self.root.join("gibs.lock"))?;
        self.gibs(req, utc_day()?)
    }
}

impl Live {
    // Caller holds the cross-process lock throughout pruning, requests and cooldown.
    fn gibs(&mut self, req: &Request, day: u64) -> Result<Response, String> {
        if self.cache_day != day {
            prune(&self.root, day).map_err(|e| e.to_string())?;
            self.cache_day = day;
        }
        let path = self.root.join(day.to_string()).join(request_id(req));
        if path.try_exists().map_err(|e| e.to_string())? {
            return load(&path, req, None).map(|(response, _)| response);
        }
        let response = self.exchange(req);
        std::thread::sleep(GAP);
        let response = response?;
        if response.status == 200 || response.status == 404 {
            save(&path, req, &response)?;
        }
        Ok(response)
    }
}

fn utc_day() -> Result<u64, String> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|e| e.to_string())?
        .as_secs()
        / 86_400)
}

fn prune(root: &Path, day: u64) -> std::io::Result<()> {
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        if entry
            .file_name()
            .to_str()
            .and_then(|name| name.parse::<u64>().ok())
            .is_some_and(|old| old < day)
            && entry.file_type()?.is_dir()
        {
            fs::remove_dir_all(entry.path())?;
        }
    }
    Ok(())
}

pub(super) fn lock(path: &Path) -> Result<File, String> {
    let f = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(path)
        .map_err(|e| e.to_string())?;
    loop {
        // The lock is held by the file descriptor and released on drop, including process exit.
        if unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX) } == 0 {
            return Ok(f);
        }
        let e = std::io::Error::last_os_error();
        if e.kind() != std::io::ErrorKind::Interrupted {
            return Err(e.to_string());
        }
    }
}

fn validate(req: &Request) -> Result<&str, String> {
    let (host, _) = req
        .url
        .strip_prefix("https://")
        .and_then(|s| s.split_once('/'))
        .ok_or("expected an allowlisted HTTPS URL with a path")?;
    if !HOSTS.contains(&host)
        || !req
            .url
            .bytes()
            .all(|b| matches!(b, b'!'..=b'~') && b != b'\\' && b != b'#')
        || req.max_bytes > 64 << 20
    {
        return Err("URL or byte cap outside the CI transport policy".into());
    }
    match (req.method, req.range, &req.if_match) {
        (Method::Head, None, None) if req.max_bytes == 0 => {}
        (Method::Get, None, None) => {}
        (Method::Get, Some((first, last)), Some(etag))
            if last.checked_sub(first).and_then(|n| n.checked_add(1))
                == Some(req.max_bytes as u64)
                && (3..=128).contains(&etag.len())
                && etag.starts_with('"')
                && etag.ends_with('"')
                && etag.as_bytes()[1..etag.len() - 1]
                    .iter()
                    .all(|b| b.is_ascii_hexdigit() || *b == b'-') => {}
        _ => return Err("invalid HEAD or conditional range request".into()),
    }
    if host == GIBS && (req.method != Method::Get || req.range.is_some()) {
        return Err("GIBS tile requests require an unconditional GET".into());
    }
    Ok(host)
}

fn configure<'a>(curl: &'a mut Command, req: &Request) -> &'a mut Command {
    // -q comes first to disable ~/.curlrc. A clean environment blocks proxy,
    // user CA overrides, TLS logging, and external configuration.
    curl.env_clear().stdin(Stdio::null()).args([
        "-q",
        "--silent",
        "--show-error",
        "--globoff",
        "--http1.1",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--max-redirs",
        "0",
        "--retry",
        "0",
        "--noproxy",
        "*",
        "--connect-timeout",
        "10",
        "--max-time",
        "60",
        "--user-agent",
        USER_AGENT,
        "--header",
        "Accept-Encoding: identity",
    ]);
    if req.method == Method::Head {
        curl.arg("--head");
    } else {
        curl.args(["--include", "--max-filesize"])
            .arg(req.max_bytes.max(1).to_string());
    }
    if let (Some((a, b)), Some(etag)) = (req.range, &req.if_match) {
        curl.arg("--range").arg(format!("{a}-{b}"));
        curl.arg("--header").arg(format!("If-Match: {etag}"));
    }
    curl
}

fn response(stream: &mut impl BufRead, req: &Request) -> Result<Response, String> {
    let mut remaining = 16_384u64;
    let mut line = Vec::new();
    let mut line = || -> Result<String, String> {
        line.clear();
        let n = stream
            .take(remaining)
            .read_until(b'\n', &mut line)
            .map_err(|e| e.to_string())?;
        remaining -= n as u64;
        if !line.ends_with(b"\r\n") {
            return Err("incomplete or oversized HTTP headers".into());
        }
        String::from_utf8(line[..n - 2].to_vec()).map_err(|_| "invalid HTTP header".into())
    };
    let mut res = loop {
        let status = line()?
            .split_ascii_whitespace()
            .nth(1)
            .and_then(|s| s.parse::<u16>().ok())
            .filter(|s| (100..=599).contains(s))
            .ok_or("bad HTTP status")?;
        let mut res = Response {
            status,
            content_length: None,
            content_range: None,
            etag: None,
            body: vec![],
        };
        loop {
            let field = line()?;
            if field.is_empty() {
                break;
            }
            let (name, value) = field.split_once(':').ok_or("bad HTTP header")?;
            let value = value.trim();
            match name.to_ascii_lowercase().as_str() {
                "content-length" if res.content_length.is_none() => {
                    res.content_length = Some(value.parse().map_err(|_| "bad Content-Length")?);
                }
                "content-range" if res.content_range.is_none() => {
                    let (range, total) = value
                        .strip_prefix("bytes ")
                        .and_then(|s| s.split_once('/'))
                        .ok_or("bad Content-Range")?;
                    let (first, last) = range.split_once('-').ok_or("bad Content-Range")?;
                    res.content_range = Some((
                        first.parse().map_err(|_| "bad Content-Range start")?,
                        last.parse().map_err(|_| "bad Content-Range end")?,
                        total.parse().map_err(|_| "bad Content-Range total")?,
                    ));
                }
                "etag" if res.etag.is_none() => res.etag = Some(value.to_string()),
                "content-length" | "content-range" | "etag" => {
                    return Err("duplicate response header".into())
                }
                "content-encoding" if !value.eq_ignore_ascii_case("identity") => {
                    return Err("unexpected Content-Encoding".into());
                }
                _ => {}
            }
        }
        if status >= 200 {
            break res;
        }
        if status == 101 {
            return Err("HTTP upgrade refused".into());
        }
    };
    if req.method == Method::Get && res.content_length.is_some_and(|n| n > req.max_bytes as u64) {
        return Err("response exceeds the streaming byte cap".into());
    }
    let mut chunk = [0u8; 8192];
    loop {
        let room = (req.max_bytes - res.body.len() + 1).min(chunk.len());
        let n = stream.read(&mut chunk[..room]).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        if n > req.max_bytes - res.body.len() {
            return Err("response exceeds the streaming byte cap".into());
        }
        res.body.extend_from_slice(&chunk[..n]);
    }
    Ok(res)
}

#[cfg(test)]
mod tests;
