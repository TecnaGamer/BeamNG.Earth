use std::collections::BTreeMap;
use std::fs::{self, File};
use std::path::{Path, PathBuf};

use ed25519_dalek::{Signature, VerifyingKey};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::frame::compressor;
use crate::grib::{inspect_gzip, read_capped, wrap_lon, Metadata, MAX_DOWNLOAD};
use crate::{decode_gzip, encode_frame, hex, quantize, Domain, Grid, Result, BUCKET_S};

pub type EnvelopeSigner<'a> = dyn Fn(&[u8]) -> [u8; 64] + 'a;

const MRMS_URL: &str = "https://registry.opendata.aws/noaa-mrms-pds";
const ATTRIBUTION: &str = concat!(
    "Radar data: NOAA Multi-Radar/Multi-Sensor System (MRMS), accessed from ",
    "https://registry.opendata.aws/noaa-mrms-pds, public domain. Resampled and quantised by BeamNG.Earth; ",
    "this is a modified derivative, not an official NOAA/NWS product, and NOAA does not endorse BeamNG.Earth. ",
    "Canadian radar data was provided courtesy of Environment Canada.",
);
const MAX_INPUT_FILES: usize = 65_536;
const INDEX_BUCKETS: usize = 90 * 60 / BUCKET_S as usize;

#[derive(Debug, Default)]
pub struct ReplayStats {
    pub frames: usize,
    pub unknown_flags: usize,
    pub max_echo_pixels: u32,
}

struct Recording {
    key: String,
    path: PathBuf,
    meta: Metadata,
    sha256: [u8; 32],
}

type Bucket = [Option<Recording>; 3];

fn read_download(path: &Path) -> Result<Vec<u8>> {
    read_capped(
        File::open(path)?,
        MAX_DOWNLOAD,
        "gzip object exceeds 65 MiB",
    )
}

fn recordings(input: &Path, domain: Domain, grid: Grid) -> Result<BTreeMap<u32, Bucket>> {
    let mut buckets: BTreeMap<u32, Bucket> = BTreeMap::new();
    let mut count = 0;
    for entry in fs::read_dir(input)? {
        let entry = entry?;
        let name = entry.file_name();
        let Some(key) = name.to_str().filter(|key| key.ends_with(".grib2.gz")) else {
            continue;
        };
        if !entry.file_type()?.is_file() {
            continue;
        }
        count += 1;
        if count > MAX_INPUT_FILES {
            return Err("replay input exceeds 65,536 GRIB2 files".into());
        }
        let path = entry.path();
        let (meta, sha256) = read_download(&path)
            .and_then(|bytes| inspect_gzip(&bytes))
            .map_err(|e| format!("{}: {e}", path.display()))?;
        if meta.grid != grid {
            return Err(format!(
                "{}: GRIB2 grid {:?} does not match the pinned {} grid {:?}",
                path.display(),
                meta.grid,
                domain.id(),
                grid
            )
            .into());
        }
        let slot = &mut buckets
            .entry(meta.valid_unix / u32::from(BUCKET_S))
            .or_default()[meta.product.slot()];
        if slot.as_ref().is_none_or(|old| {
            meta.valid_unix > old.meta.valid_unix
                || (meta.valid_unix == old.meta.valid_unix && key < old.key.as_str())
        }) {
            *slot = Some(Recording {
                key: key.into(),
                path,
                meta,
                sha256,
            });
        }
    }
    buckets.retain(|_, products| products[0].is_some());
    Ok(buckets)
}

pub fn replay(
    input: &Path,
    output: &Path,
    domain: Domain,
    signing: Option<(&VerifyingKey, &EnvelopeSigner<'_>)>,
) -> Result<ReplayStats> {
    let grid = domain
        .expected_grid()
        .ok_or_else(|| format!("no pinned MRMS grid for domain {}", domain.id()))?;
    let output_radar = output.join("radar");
    if output_radar.try_exists()? {
        return Err("replay needs a fresh output directory without a radar tree".into());
    }
    let buckets = recordings(input, domain, grid)?;
    let &newest = buckets
        .keys()
        .next_back()
        .ok_or("replay input contains no reflectivity")?;
    // Advancing time to the end of the last recorded bucket makes replay
    // deterministic without a wall clock or the live relay's arrival timeout.
    let generated = (u64::from(newest) + 1) * u64::from(BUCKET_S);
    let sources = sources_json(domain, grid, generated);
    let sources_hash = hex(&Sha256::digest(&sources));
    fs::create_dir_all(output)?;
    let staging = tempfile::tempdir_in(output)?;
    let radar = staging.path().join("radar");
    let r1 = radar.join("r1");
    let domain_dir = r1.join(domain.id());
    let frame_dir = domain_dir.join("f");
    fs::create_dir_all(&frame_dir)?;
    fs::write(r1.join("sources"), envelope(b"BNRS", &sources, signing)?)?;
    fs::write(
        radar.join("README.txt"),
        format!("{ATTRIBUTION}\nAs is, may be delayed or wrong; not for safety use.\n"),
    )?;

    let mut frames = Vec::with_capacity(INDEX_BUCKETS);
    let mut stats = ReplayStats::default();
    let mut previous = None;
    for (bucket, products) in buckets {
        let mut inputs = Vec::new();
        for recording in products.into_iter().flatten() {
            let input = read_download(&recording.path)
                .and_then(|bytes| decode_gzip(&bytes))
                .and_then(|grib| {
                    if grib.meta != recording.meta || grib.sha256 != recording.sha256 {
                        return Err("input changed during replay".into());
                    }
                    quantize(&grib)
                })
                .map_err(|e| format!("{}: {e}", recording.path.display()))?;
            stats.unknown_flags += input.unknown_flags;
            inputs.push(input);
        }
        let frame = encode_frame(domain, bucket, &inputs, previous.as_ref())?;
        let hash = hex(&frame.head_sha256);
        fs::write(frame_dir.join(format!("{bucket}.{hash}")), &frame.bytes)?;
        if newest - bucket < INDEX_BUCKETS as u32 {
            frames.push(json!({"b":bucket, "h":hash, "n":frame.head_len, "z":frame.bytes.len()}));
        }
        stats.frames += 1;
        stats.max_echo_pixels = stats.max_echo_pixels.max(frame.echo_pixels);
        previous = Some(frame.history);
    }
    let index = json_bytes(&json!({
        "bucket_s": BUCKET_S, "domain": domain.id(), "fmt": 1,
        "frames": frames, "generated": generated,
        "relay": concat!("wxrelay ", env!("CARGO_PKG_VERSION")),
        "sources": sources_hash,
    }));
    fs::write(
        domain_dir.join("latest"),
        envelope(b"BNRI", &index, signing)?,
    )?;
    fs::rename(radar, output_radar)?;
    Ok(stats)
}

fn sources_json(domain: Domain, grid: Grid, generated: u64) -> Vec<u8> {
    json_bytes(&json!({
        "domains": [{
            "bucket_s": BUCKET_S, "delay_s": 240,
            "grid": {"dlat":grid.dlat, "dlon":grid.dlon, "lat0":grid.lat0, "lon0":grid.lon0, "nx":grid.nx, "ny":grid.ny},
            "id": domain.id(), "max_age_s": 900, "num": domain.num(), "sources": [1],
        }],
        "fmt": 1, "generated": generated,
        "sources": [{
            "attribution": ATTRIBUTION, "id": "mrms", "kind": "radar", "licence": "public-domain",
            "name": "NOAA MRMS", "num": 1, "polygons": footprint(grid), "quality": 255,
            "rank": 100, "url": MRMS_URL,
        }],
    }))
}

fn footprint(grid: Grid) -> Vec<[[i64; 2]; 4]> {
    let top = i64::from(grid.lat0) + i64::from(grid.dlat / 2);
    let north = top.min(90_000_000);
    let south = (top - i64::from(grid.ny) * i64::from(grid.dlat)).max(-90_000_000);
    let west = i64::from(wrap_lon(i64::from(grid.lon0) - i64::from(grid.dlon / 2)));
    let east = west + i64::from(grid.nx) * i64::from(grid.dlon);
    let ring = |w, e| [[w, south], [e, south], [e, north], [w, north]];
    if east <= 180_000_000 {
        vec![ring(west, east.min(179_999_999))]
    } else {
        vec![
            ring(west, 179_999_999),
            ring(-180_000_000, east - 360_000_000),
        ]
    }
}

fn json_bytes(value: &Value) -> Vec<u8> {
    // The schema's values are integers, arrays and ASCII strings with no
    // controls. serde_json's default map is bytewise sorted, no preserve_order.
    value.to_string().into_bytes()
}

fn envelope(
    magic: &[u8; 4],
    raw: &[u8],
    signing: Option<(&VerifyingKey, &EnvelopeSigner<'_>)>,
) -> Result<Vec<u8>> {
    if raw.is_empty() || raw.len() > 65_536 {
        return Err("radar JSON length is outside the r1 envelope limit".into());
    }
    let mut envelope = Vec::new();
    envelope.extend(magic);
    envelope.extend([1, 0, 0, 0]);
    let signature = if let Some((expected_key, sign)) = signing {
        let mut message = Vec::with_capacity(5 + raw.len());
        message.extend(&envelope[..5]);
        message.extend(raw);
        let signature = sign(&message);
        expected_key
            .verify_strict(&message, &Signature::from_bytes(&signature))
            .map_err(|_| "radar envelope signature failed strict verification")?;
        signature
    } else {
        [0; 64]
    };
    envelope.extend(signature);
    envelope.extend((raw.len() as u32).to_le_bytes());
    envelope.extend(compressor()?.compress(raw)?);
    if envelope.len() > 65_536 + 76 {
        return Err("compressed radar envelope exceeds the r1 wire limit".into());
    }
    Ok(envelope)
}
