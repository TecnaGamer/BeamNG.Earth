//! Offline snowpack builder inputs. Enable `snowpack-inputs`, or include this module
//! alongside snow, snowpack and snowobs using the J3 builder's path-module layout.
//! `snowpack-eccodes` enables the GFS decoder and fetcher.
//!
//! `pub struct Forcing { pub z_cell: i16, pub fields: [i32; snow::NF] }`
//! Fields use snow.rs's order, kernel units and i32::MIN missing value. The snowpack
//! encoder writes them as i16 with its wire sentinel. Observations stay discrete.
//!
//! ```text
//! ADAPTER_VERSION: u32
//! gfs_source_hour(h0: u32, valid: u32) -> Result<(u32, u8), String>
//! gfs_url(cycle: u32, lead: u8) -> Result<String, String>
//! gfs_ranges(cycle: u32, lead: u8, idx: &[u8], object_len: u64) -> Result<Vec<GfsRange>, String>
//! unsafe Eccodes::open(path: &Path, api_version: u64, expected_library_sha256: [u8; 32],
//!     definitions_path: &Path) -> Result<Eccodes, String>
//! Eccodes::library_sha256(&self) -> [u8; 32]
//! Eccodes::definitions_sha256(&self) -> [u8; 32]
//! Eccodes::source_hashes(&self) -> &EccodesSourceHashes
//! Eccodes::verify_after(&self) -> Result<(), String>
//! fetch_gfs_hour(cycle: u32, lead: u8, http: &mut impl Transport, decoder: &Eccodes,
//!     log: &mut impl FnMut(InputSize)) -> Result<GfsHour, String>
//! GfsHour::quantize(&self, previous: Option<&GfsHour>) -> Result<GfsGrid, String>
//! GfsGrid::failure_counts(&self) -> GfsFailureCounts
//! GfsGrid::cell(&self, ci: u16, cj: u16, local_hour: u8, local_month: u8)
//!     -> Result<Option<GfsCell>, String>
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
//! A GFS record at V uses instantaneous fields at V and PRATE/DSWRF means over (V-1,V].
//! Catch-up from H0-240 uses f001-f006 of each archived cycle. At H0 use f006 of H0-6, then use
//! f001-f041 of H0 for V=H0+1 through H0+41. Call quantize with the preceding
//! lead from the same cycle when recovering one hour from a multi-hour mean.
//!
//! Source cycles are UTC YYYYMMDDHH and dates are YYYYMMDD. The caller derives both
//! local hour and local month from the valid hour with pinned tzdata. GfsCell adds
//! an is_sea flag to the forcing; None signals a rejected cell. Report the per-lead
//! failure counts, including sea-only failures and the sea_snod_zero_points fill count
//! (open-water SNOD is bitmap-missing and reads as 0 mm). Use ADAPTER_VERSION in the carry header.
//! After the last decode, call Eccodes::verify_after and include Eccodes::source_hashes
//! in the manifest sources.
//!
//! Replay freezes the full request keys and body SHA-256s, including the GIBS color
//! map. Live transport implementations follow the J2c contract below.

#[cfg(feature = "snowpack-eccodes")]
#[path = "snowpack_inputs/eccodes.rs"]
mod eccodes;
#[path = "snowpack_inputs/inventory.rs"]
mod inventory;
pub(crate) use inventory::Inventory;
#[cfg(feature = "cloudmodel")]
pub(crate) use {eccodes::GribMessage, gfs::clamp_packed};
#[path = "snowpack_inputs/gfs.rs"]
mod gfs;
#[path = "snowpack_inputs/observations.rs"]
mod observations;

#[cfg(all(test, feature = "snowpack-eccodes"))]
pub(crate) use eccodes::fixture_decoder;
#[cfg(feature = "snowpack-eccodes")]
pub use eccodes::{Eccodes, EccodesLibraryHash, EccodesSourceHashes};
#[cfg(feature = "snowpack-eccodes")]
pub use gfs::fetch_gfs_hour;
pub use gfs::{
    gfs_ranges, gfs_source_hour, gfs_url, Forcing, GfsCell, GfsFailureCounts, GfsGrid, GfsHour,
    GfsRange, MAX_BAD_PERMILLE,
};
pub use observations::{
    fetch_gibs_tile, gibs_clear_day, ims_url, read_ims, ClearDay, GibsKey, GibsTile, ImsWindow,
};
#[cfg(feature = "snowpack-assemble")]
pub use observations::read_ims_raster;

use sha2::{Digest, Sha256};

/// Version of the input adapter behavior recorded in the builder's carry header.
/// 4: a bitmap-missing GFS SNOD at a sea point reads as 0 mm instead of failing the point.
/// 5: a recovered PRATE/DSWRF hour short by under half an output step reads as 0.
pub const ADAPTER_VERSION: u32 = 5;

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

/// J2c live transport must use HTTPS and allow only the exact hosts
/// noaa-gfs-bdp-pds.s3.amazonaws.com, noaadata.apps.nsidc.org, and gibs.earthdata.nasa.gov.
/// Perform one exchange per call with redirects and automatic retries disabled.
/// Enforce Request::max_bytes while streaming, before buffering more than the cap.
/// Share a limit of at most four GIBS requests per second across the whole CI run,
/// including across processes, and share the GIBS tile cache per UTC day.
///
/// Use the complete Request as a raw-cache key. For replay, use frozen responses and
/// verify the manifest's content hashes.
pub trait Transport {
    fn send(&mut self, request: &Request) -> Result<Response, String>;

    /// A live implementation with its own shared lane, or a frozen replay.
    fn handles_gibs_pacing(&self) -> bool {
        false
    }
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
