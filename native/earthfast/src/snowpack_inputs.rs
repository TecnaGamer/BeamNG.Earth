//! Offline snowpack builder inputs. Enable `snowpack-inputs`, or include this module
//! alongside snow, snowpack and snowobs using the J3 builder's path-module layout.
//! `snowpack-eccodes` enables the GFS decoder and fetcher.
//!
//! `pub struct Forcing { pub z_cell: i16, pub fields: [i32; snow::NF] }`
//! Fields use snow.rs's order, kernel units and i32::MIN missing value. The snowpack
//! encoder writes them as i16 with its wire sentinel. Observations stay discrete.
//!
//! ```text
//! gfs_url(cycle: u32, lead: u8) -> Result<String, String>
//! gfs_ranges(cycle: u32, lead: u8, idx: &[u8], object_len: u64) -> Result<Vec<GfsRange>, String>
//! unsafe Eccodes::open(path: &Path, api_version: u64) -> Result<Eccodes, String>
//! fetch_gfs_hour(cycle: u32, lead: u8, http: &mut impl Transport, decoder: &Eccodes,
//!     log: &mut impl FnMut(InputSize)) -> Result<GfsHour, String>
//! GfsHour::quantize(&self, previous: Option<&GfsHour>) -> Result<GfsGrid, String>
//! GfsGrid::cell(&self, ci: u16, cj: u16, local_hour: u8, utc_month: u8) -> Result<Option<Forcing>, String>
//! ims_url(file_day: u32) -> Result<String, String>
//! read_ims(file_day: u32, gz: &[u8], windows: &[(usize, usize, usize, usize)],
//!     log: &mut impl FnMut(InputSize)) -> Result<Vec<ImsWindow>, String>
//! GibsKey::url(self) -> Result<String, String>
//! GibsTile::decode(png: &[u8], colors: &[(u32, u8)]) -> Result<GibsTile, String>
//! fetch_gibs_tile(key: GibsKey, http: &mut impl Transport, colors: &[(u32, u8)],
//!     log: &mut impl FnMut(InputSize)) -> Result<Option<GibsTile>, String>
//! gibs_clear_day(build_day: u32, pixels: &[(u32, u32)],
//!     tile: impl FnMut(GibsKey) -> Result<Option<GibsTile>, String>) -> Result<Option<ClearDay>, String>
//! Transport::send(&mut self, request: &Request) -> Result<Response, String>
//! ```
//!
//! Cycles are UTC YYYYMMDDHH. Dates are YYYYMMDD, including the date in an IMS filename.
//! The caller provides the pinned local hour and UTC month and a synchronous HTTP or frozen-byte
//! transport. Replay freezes the request keys and body SHA-256s, including the GIBS color
//! map. There is no implicit source selection by the current date.

#[cfg(feature = "snowpack-eccodes")]
#[path = "snowpack_inputs/eccodes.rs"]
mod eccodes;
#[path = "snowpack_inputs/gfs.rs"]
mod gfs;
#[path = "snowpack_inputs/observations.rs"]
mod observations;

#[cfg(feature = "snowpack-eccodes")]
pub use eccodes::Eccodes;
#[cfg(feature = "snowpack-eccodes")]
pub use gfs::fetch_gfs_hour;
pub use gfs::{gfs_ranges, gfs_url, Forcing, GfsGrid, GfsHour, GfsRange};
pub use observations::{
    fetch_gibs_tile, gibs_clear_day, ims_url, read_ims, ClearDay, GibsKey, GibsTile, ImsWindow,
};

use sha2::{Digest, Sha256};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Method {
    Get,
    Head,
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Request {
    pub method: Method,
    pub url: String,
    /// Inclusive HTTP byte interval. Request identity encoding.
    pub range: Option<(u64, u64)>,
    /// The strong S3 ETag observed with HEAD. Forward as If-Match for every range.
    pub if_match: Option<String>,
    pub max_bytes: usize,
}

impl Request {
    fn get(url: String, max_bytes: usize) -> Self {
        Self {
            method: Method::Get,
            url,
            range: None,
            if_match: None,
            max_bytes,
        }
    }

    fn send(&self, http: &mut impl Transport) -> Result<Response, String> {
        let response = http.send(self)?;
        if response.body.len() > self.max_bytes {
            return Err(format!("{} exceeds byte cap {}", self.url, self.max_bytes));
        }
        Ok(response)
    }
}

#[derive(Clone, Debug)]
pub struct Response {
    pub status: u16,
    /// Total object length from Content-Length on HEAD.
    pub content_length: Option<u64>,
    /// Inclusive start, inclusive end, total object length from Content-Range.
    pub content_range: Option<(u64, u64, u64)>,
    pub etag: Option<String>,
    pub body: Vec<u8>,
}

/// Use the complete Request as a raw-cache key. For replay, use frozen responses and
/// verify the manifest's content hashes. Live implementations must enforce max_bytes
/// while reading and perform one exchange per call, with no redirects or automatic retries.
pub trait Transport {
    fn send(&mut self, request: &Request) -> Result<Response, String>;
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct InputSize {
    /// Full source URL, with range and object ETag for ranged content.
    pub key: String,
    pub bytes: usize,
    pub sha256: [u8; 32],
}

fn record(key: String, body: &[u8], log: &mut impl FnMut(InputSize)) {
    log(InputSize {
        key,
        bytes: body.len(),
        sha256: Sha256::digest(body).into(),
    });
}
