//! Frozen responses use the complete J2a Request as their cache key.
use super::{atomic, io, read, sha, Sources};
use crate::snowpack::sha256;
use crate::snowpack_inputs::{Method, Request, Response, Transport};
use std::path::{Path, PathBuf};

type Header = (
    u16,
    Option<u64>,
    Option<(u64, u64, u64)>,
    Option<String>,
    String,
);

fn request_id(r: &Request) -> String {
    sha(&serde_json::to_vec(&(
        r.method == Method::Head,
        &r.url,
        r.range,
        &r.if_match,
        r.max_bytes,
    ))
    .unwrap())
}

pub struct Frozen {
    dir: PathBuf,
    upstream: Option<Box<dyn Transport>>,
    replay: Option<Sources>,
    seen: Sources,
}

impl Frozen {
    pub fn new(dir: &Path, upstream: Option<Box<dyn Transport>>, replay: Option<Sources>) -> Self {
        Self {
            dir: dir.into(),
            upstream,
            replay,
            seen: Sources::default(),
        }
    }

    pub fn record(&self, sources: &mut Sources) -> Result<(), String> {
        for (key, &digest) in &self.seen.0 {
            sources.add(key, digest)?;
        }
        Ok(())
    }
}

impl Transport for Frozen {
    fn handles_gibs_pacing(&self) -> bool {
        true
    }

    fn send(&mut self, req: &Request) -> Result<Response, String> {
        let id = request_id(req);
        let path = self.dir.join(&id);
        let key = format!("http:{id}");
        if let Some(pins) = &self.replay {
            let expected = *pins
                .0
                .get(&key)
                .ok_or_else(|| format!("missing frozen response pin for {}", req.url))?;
            let (response, digest) = load(&path, req, Some(expected))?;
            self.seen.add(&key, digest)?;
            return Ok(response);
        }
        if path.try_exists().map_err(io)? {
            let (response, digest) = load(&path, req, self.seen.0.get(&key).copied())?;
            self.seen.add(&key, digest)?;
            return Ok(response);
        }
        // Serialize the first GIBS capture across workers sharing a frozen
        // response directory, including workers with different upstream caches.
        #[cfg(all(feature = "snowpack-live", target_os = "linux"))]
        let _capture = if self.upstream.is_some() && req.url.starts_with(live::GIBS_URL) {
            std::fs::create_dir_all(&self.dir).map_err(io)?;
            let lock = live::lock(&self.dir.join("capture.lock"))?;
            if path.try_exists().map_err(io)? {
                let (response, digest) = load(&path, req, self.seen.0.get(&key).copied())?;
                self.seen.add(&key, digest)?;
                return Ok(response);
            }
            Some(lock)
        } else {
            None
        };
        if self.seen.0.contains_key(&key) {
            return Err(format!("frozen response disappeared for {}", req.url));
        }
        let response = self
            .upstream
            .as_mut()
            .ok_or_else(|| {
                format!(
                    "missing frozen response for {} ({})",
                    req.url,
                    path.display()
                )
            })?
            .send(req)?;
        if (200..300).contains(&response.status) || response.status == 404 {
            self.seen.add(&key, save(&path, req, &response)?)?;
        }
        Ok(response)
    }
}

fn save(path: &Path, req: &Request, res: &Response) -> Result<[u8; 32], String> {
    let head = (
        res.status,
        res.content_length,
        res.content_range,
        &res.etag,
        sha(&res.body),
    );
    let mut data = serde_json::to_vec(&head).map_err(|e| e.to_string())?;
    data.push(b'\n');
    if res.body.len() > req.max_bytes || data.len() > 4096 {
        return Err("response exceeds frozen file cap".into());
    }
    data.extend_from_slice(&res.body);
    atomic(path, &data)?;
    Ok(sha256(&data))
}

fn load(
    path: &Path,
    req: &Request,
    expected: Option<[u8; 32]>,
) -> Result<(Response, [u8; 32]), String> {
    let mut data = read(path, req.max_bytes.checked_add(4096).ok_or("bad cap")?)?;
    let actual = sha256(&data);
    if expected.is_some_and(|want| want != actual) {
        return Err(format!(
            "frozen response SHA-256 mismatch for {} ({})",
            req.url,
            path.display()
        ));
    }
    let end = data
        .iter()
        .take(4096)
        .position(|&b| b == b'\n')
        .ok_or("bad frozen header")?;
    let (status, content_length, content_range, etag, digest): Header =
        serde_json::from_slice(&data[..end]).map_err(|e| e.to_string())?;
    let body = data.split_off(end + 1);
    if body.len() > req.max_bytes || sha(&body) != digest {
        return Err(format!("invalid frozen body for {}", req.url));
    }
    Ok((
        Response {
            status,
            content_length,
            content_range,
            etag,
            body,
        },
        actual,
    ))
}

#[cfg(all(feature = "snowpack-live", target_os = "linux"))]
pub mod live;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::assemble::{replay_sources, tests::temp};
    use std::fs;

    #[test]
    fn j2c_replay_requires_a_pinned_inventory_at_start() {
        let d = temp();
        let mut cfg = serde_json::json!({});
        let args = [
            d.0.join("build.json").display().to_string(),
            d.0.join("out").display().to_string(),
        ];
        fs::write(&args[0], "{}").unwrap();
        assert!(crate::assemble::command(&args)
            .unwrap_err()
            .contains("missing source_inventory_sha256"));
        let inventory = format!("ground_manifest {}\n", sha(b"ground"));
        cfg["source_files"] = "source-files.txt".into();
        cfg["source_inventory_sha256"] = sha(inventory.as_bytes()).into();
        fs::write(d.0.join("source-files.txt"), &inventory).unwrap();
        assert!(replay_sources(&cfg, &d.0).unwrap().is_some());
        fs::write(d.0.join("source-files.txt"), format!("{inventory}\n")).unwrap();
        assert!(replay_sources(&cfg, &d.0)
            .err()
            .unwrap()
            .contains("SHA-256 mismatch"));
    }

    #[test]
    fn j2c_replay_checks_frozen_bytes_before_parsing() {
        let d = temp();
        let path = d.0.join("responses");
        let req = Request {
            method: Method::Get,
            url: "https://example.invalid/ims.gz".into(),
            range: None,
            if_match: None,
            max_bytes: 64,
        };
        let id = request_id(&req);
        let file = path.join(&id);
        let mut res = Response {
            status: 200,
            content_length: Some(2),
            content_range: None,
            etag: None,
            body: b"ok".to_vec(),
        };
        let want = save(&file, &req, &res).unwrap();
        let mut capture = Frozen::new(&path, None, None);
        assert_eq!(capture.send(&req).unwrap().body, b"ok");
        let mut observed = Sources::default();
        capture.record(&mut observed).unwrap();
        observed.write(&d.0, None).unwrap();
        let inventory = d.0.join("source-files.txt");
        let pins = Sources::load(&inventory, &sha(&fs::read(&inventory).unwrap())).unwrap();
        assert_eq!(pins.0[&format!("http:{id}")], want);

        let mut replay = Frozen::new(&path, None, Some(pins));
        assert_eq!(replay.send(&req).unwrap().body, b"ok");
        // A forged payload and a matching inner digest still fail the inventory pin.
        res.body = b"not a gzip stream".to_vec();
        res.content_length = Some(res.body.len() as u64);
        save(&file, &req, &res).unwrap();
        assert!(load(&file, &req, None).is_ok());
        assert!(replay
            .send(&req)
            .unwrap_err()
            .contains("frozen response SHA-256 mismatch"));
        // Headers, status/absence, and even malformed envelopes are checked before parsing.
        res.status = 404;
        save(&file, &req, &res).unwrap();
        assert!(replay
            .send(&req)
            .unwrap_err()
            .contains("frozen response SHA-256 mismatch"));
        fs::write(&file, b"bad header").unwrap();
        assert!(replay
            .send(&req)
            .unwrap_err()
            .contains("frozen response SHA-256 mismatch"));
        let mut unlisted = Frozen::new(&path, None, Some(Sources::default()));
        assert!(unlisted
            .send(&req)
            .unwrap_err()
            .contains("missing frozen response pin"));
    }
}
