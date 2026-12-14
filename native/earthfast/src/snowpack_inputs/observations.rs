//! Daily IMS and clear-day GIBS observations in the snowobs.rs class layout.
//!
//! The J2c live transport uses HTTPS only, with the exact host allowlist
//! noaa-gfs-bdp-pds.s3.amazonaws.com, noaadata.apps.nsidc.org, and
//! gibs.earthdata.nasa.gov. It disables redirects and enforces each request's
//! byte cap while streaming. GIBS traffic shares a limit of four requests per
//! second across the whole CI run, even if the run has multiple processes.
//! Cache GIBS tiles per UTC day with the full GibsKey and frozen source identity.
//! The in-process lane below paces calls within a single builder process.
use super::{record, InputSize, Request, Transport};
use crate::{snowobs, snowpack};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub use snowobs::ImsWindow;

const IMS_BYTES_MAX: usize = 64 * 1024 * 1024;
const TILE_BYTES_MAX: usize = 2 * 1024 * 1024;
const PX: u32 = snowobs::GIBS_TILE_PX as u32;
const ROWS: u32 = 80;
const COLS: u32 = 160;
const GIBS_GAP: Duration = Duration::from_millis(250);
// Share one request lane across all builder threads and callers in the process.
static GIBS_LANE: Mutex<()> = Mutex::new(());

pub fn ims_url(file_day: u32) -> Result<String, String> {
    let day = snowpack::ymd_day(file_day).ok_or("invalid IMS date")?;
    let year = file_day / 10_000;
    let jan_1 = snowpack::ymd_day(year * 10_000 + 101).unwrap();
    let doy = day - jan_1 + 1;
    Ok(format!("https://noaadata.apps.nsidc.org/NOAA/G02156/GIS/1km/{year}/ims{year}{doy:03}_1km_GIS_v1.3.tif.gz"))
}

/// Read inclusive (r0, r1, c0, c1) windows in request order, in a single inflate
/// of the daily gzip. Outputs are the five raw IMS classes. Use ims_obs to map
/// them to the three observation classes shared with GIBS.
pub fn read_ims(
    file_day: u32,
    gz: &[u8],
    windows: &[(usize, usize, usize, usize)],
    log: &mut impl FnMut(InputSize),
) -> Result<Vec<ImsWindow>, String> {
    read_ims_windows(file_day, gz, windows, IMS_BYTES_MAX, log)
}

/// The global assembler reads each daily raster once and visits its J3 pixels in shard order.
#[cfg(feature = "snowpack-assemble")]
pub fn read_ims_raster(
    file_day: u32,
    gz: &[u8],
    log: &mut impl FnMut(InputSize),
) -> Result<ImsWindow, String> {
    let n = snowobs::IMS_N;
    let mut windows = read_ims_windows(file_day, gz, &[(0, n - 1, 0, n - 1)], n * n, log)?;
    windows.pop().ok_or_else(|| "missing IMS raster".into())
}

fn read_ims_windows(
    file_day: u32,
    gz: &[u8],
    windows: &[(usize, usize, usize, usize)],
    max_pixels: usize,
    log: &mut impl FnMut(InputSize),
) -> Result<Vec<ImsWindow>, String> {
    let url = ims_url(file_day)?;
    if gz.len() > IMS_BYTES_MAX {
        return Err("IMS gzip exceeds byte cap".into());
    }
    let mut total = 0;
    for &(r0, r1, c0, c1) in windows {
        if r0 > r1 || c0 > c1 || r1 >= snowobs::IMS_N || c1 >= snowobs::IMS_N {
            return Err("invalid IMS window".into());
        }
        total += (r1 - r0 + 1) * (c1 - c0 + 1);
        if total > max_pixels {
            return Err("IMS windows exceed pixel cap".into());
        }
    }
    let out = snowobs::ims_windows_limited(gz, windows, 1024 * 1024)?;
    if out.iter().any(|w| w.v.iter().any(|&v| v > 4)) {
        return Err("unknown IMS class in requested windows".into());
    }
    record(url, gz, log);
    Ok(out)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct GibsKey {
    pub day: u32,
    /// One-based ID in snowpack::CLEAR_LAYERS.
    pub layer: u8,
    pub row: u8,
    pub col: u8,
}

impl GibsKey {
    pub fn url(self) -> Result<String, String> {
        let layer = self
            .layer
            .checked_sub(1)
            .and_then(|i| snowpack::CLEAR_LAYERS.get(usize::from(i)))
            .ok_or("invalid GIBS layer")?;
        if snowpack::ymd_day(self.day).is_none()
            || u32::from(self.row) >= ROWS
            || u32::from(self.col) >= COLS
        {
            return Err("invalid GIBS date or tile coordinate".into());
        }
        let (y, m, d) = (self.day / 10_000, self.day / 100 % 100, self.day % 100);
        Ok(format!(
            "https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/{layer}/default/{y:04}-{m:02}-{d:02}/500m/7/{}/{}.png",
            self.row, self.col
        ))
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GibsTile {
    /// 512 x 512 row-major NDSI values or flag codes, per the supplied GIBS color map.
    pub values: Arc<[u8]>,
}

impl GibsTile {
    /// colors is the pinned GIBS RGB (0xRRGGBB) to NDSI/flag lookup, including
    /// both opaque colors and any explicit entries for no data.
    pub fn decode(png: &[u8], colors: &[(u32, u8)]) -> Result<GibsTile, String> {
        let dim = (snowobs::GIBS_TILE_PX as u32).to_be_bytes();
        if png.len() > TILE_BYTES_MAX
            || png.get(..16) != Some(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
            || png.get(16..20) != Some(&dim)
            || png.get(20..24) != Some(&dim)
        {
            return Err("GIBS PNG has the wrong header, dimensions or size".into());
        }
        if colors.is_empty()
            || colors.len() > 256
            || colors
                .iter()
                .any(|&(rgb, v)| rgb > 0xff_ffff || (101..200).contains(&v))
        {
            return Err("invalid GIBS NDSI color map".into());
        }
        let (rgb, codes): (Vec<_>, Vec<_>) = colors.iter().copied().unzip();
        let (width, height, values) = snowobs::gibs_values(png, &rgb, &codes)?;
        if width != PX as usize || height != PX as usize || values.len() != (PX * PX) as usize {
            return Err("GIBS PNG did not yield one full tile".into());
        }
        Ok(GibsTile {
            values: values.into(),
        })
    }
}

/// Fetch and decode a single tile. A 404 is an explicit absence. Every attempted
/// transport call occupies the shared GIBS request lane, including failed calls.
pub fn fetch_gibs_tile(
    key: GibsKey,
    http: &mut impl Transport,
    colors: &[(u32, u8)],
    log: &mut impl FnMut(InputSize),
) -> Result<Option<GibsTile>, String> {
    let request = Request::get(key.url()?, TILE_BYTES_MAX);
    let response = if http.handles_gibs_pacing() {
        request.send(http)?
    } else {
        let _lane = GIBS_LANE.lock().map_err(|_| "GIBS request lane poisoned")?;
        let response = request.send(http);
        std::thread::sleep(GIBS_GAP);
        response?
    };
    match response.status {
        404 => {
            // Freeze the presence check too. The provider's error page can vary.
            record(format!("{}#404", request.url), &[], log);
            Ok(None)
        }
        200 => {
            let tile = GibsTile::decode(&response.body, colors)?;
            record(request.url, &response.body, log);
            Ok(Some(tile))
        }
        status => Err(format!("{}: GIBS GET status {status}", request.url)),
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ClearDay {
    /// The chosen day and one-based layer ID.
    pub day: u32,
    pub layer: u8,
    /// OBS_NONE / OBS_BARE / OBS_SNOW for each input pixel, in input order.
    pub obs: Vec<u8>,
}

/// Apply the S1 three-day, VIIRS-first clear-day rule. Pixels are unique global
/// (row, col) level-7 pixels on the cell's land, supplied by J3's ground pack.
/// Candidate tiles are requested in sorted row/column order. The callback may
/// reuse decoded tiles from a cache scoped to the frozen source and color map.
pub fn gibs_clear_day(
    build_day: u32,
    pixels: &[(u32, u32)],
    mut tile: impl FnMut(GibsKey) -> Result<Option<GibsTile>, String>,
) -> Result<Option<ClearDay>, String> {
    let day = snowpack::ymd_day(build_day).ok_or("invalid GIBS build date")?;
    if pixels.is_empty() {
        return Ok(None);
    }
    // At most 58 x 58 pixel centers are within a quarter-degree cell.
    if pixels.len() > 58 * 58 {
        return Err("too many GIBS pixels for a forcing cell".into());
    }
    let mut groups = BTreeMap::<_, Vec<_>>::new();
    for (i, &(r, c)) in pixels.iter().enumerate() {
        if r >= ROWS * PX || c >= COLS * PX {
            return Err("GIBS pixel outside tile matrix".into());
        }
        groups
            .entry(((r / PX) as u8, (c / PX) as u8))
            .or_default()
            .push((i, (r % PX * PX + c % PX) as usize));
    }
    for entries in groups.values_mut() {
        entries.sort_unstable_by_key(|&(_, j)| j);
        if entries.windows(2).any(|pair| pair[0].1 == pair[1].1) {
            return Err("duplicate GIBS pixel".into());
        }
    }
    for back in 1..=3 {
        let date = snowpack::h0_text(((day - back) * 24) as u32);
        let day = date[..8]
            .parse::<u32>()
            .map_err(|_| "invalid GIBS candidate date")?;
        if snowpack::ymd_day(day).is_none() {
            continue;
        }
        'layer: for layer in 1..=snowpack::CLEAR_LAYERS.len() as u8 {
            let mut raw = vec![255; pixels.len()];
            for (&(row, col), entries) in &groups {
                let Some(tile) = tile(GibsKey {
                    day,
                    layer,
                    row,
                    col,
                })?
                else {
                    continue 'layer;
                };
                if tile.values.len() != (PX * PX) as usize {
                    return Err("cached GIBS tile has the wrong size".into());
                }
                for &(out, src) in entries {
                    raw[out] = tile.values[src];
                }
            }
            let seen = raw.iter().filter(|&&v| v <= 100).count();
            let land = raw.iter().filter(|&&v| !matches!(v, 237 | 239)).count();
            if 10 * seen >= 7 * land.max(1) {
                let obs = raw
                    .into_iter()
                    .map(|v| snowobs::ndsi_obs(v, snowobs::NDSI_SNOW))
                    .collect();
                return Ok(Some(ClearDay { day, layer, obs }));
            }
        }
    }
    Ok(None)
}

#[cfg(test)]
#[path = "observations/tests.rs"]
mod tests;
