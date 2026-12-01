//! Frozen responses use the complete J2a Request as their cache key.
use super::{atomic, io, read, sha};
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
}

impl Frozen {
    pub fn new(dir: &Path, upstream: Option<Box<dyn Transport>>) -> Self {
        Self {
            dir: dir.into(),
            upstream,
        }
    }
}

impl Transport for Frozen {
    fn handles_gibs_pacing(&self) -> bool {
        true
    }

    fn send(&mut self, req: &Request) -> Result<Response, String> {
        let path = self.dir.join(request_id(req));
        let exists = path.try_exists().map_err(io)?;
        let live_gibs =
            self.upstream.is_some() && req.url.starts_with("https://gibs.earthdata.nasa.gov/");
        if exists && !live_gibs {
            return load(&path, req);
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
        if exists {
            let previous = load(&path, req)?;
            if previous.status != response.status
                || (response.status != 404 && previous.body != response.body)
            {
                return Err(format!(
                    "live GIBS response differs from the frozen copy for {}",
                    req.url
                ));
            }
        } else if (200..300).contains(&response.status) || response.status == 404 {
            save(&path, req, &response)?;
        }
        Ok(response)
    }
}

fn save(path: &Path, req: &Request, res: &Response) -> Result<(), String> {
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
    atomic(path, &data)
}

fn load(path: &Path, req: &Request) -> Result<Response, String> {
    let mut data = read(path, req.max_bytes.checked_add(4096).ok_or("bad cap")?)?;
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
    Ok(Response {
        status,
        content_length,
        content_range,
        etag,
        body,
    })
}

#[cfg(all(feature = "snowpack-live", target_os = "linux"))]
pub mod live;
