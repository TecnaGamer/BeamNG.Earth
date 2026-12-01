use super::{atomic, ground, http, read, text, Sources};
use crate::snowobs;
use crate::snowpack::{self, CLEAR_LAYERS};
use crate::snowpack_inputs::{
    fetch_gfs_hour, fetch_gibs_tile, gfs_source_hour, gibs_clear_day, ims_url, read_ims_raster,
    Eccodes, EccodesLibraryHash, GfsGrid, GfsHour, GibsKey, GibsTile, ImsWindow, InputSize, Method,
    Request, Transport,
};
use crate::Obs;
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::Path;

const DECODED_TILES: usize = 128;
type ColorMap = Vec<(u32, u8)>;

pub struct Weather {
    http: http::Frozen,
    decoder: Eccodes,
    gfs_last: Option<(u32, u8, GfsHour)>,
    day: u32,
    ims_dates: (Option<u32>, Option<u32>),
    ims: Option<(Option<ImsWindow>, Option<ImsWindow>)>,
    colors: Vec<ColorMap>,
    tiles: BTreeMap<GibsKey, (u64, Option<GibsTile>)>,
    sequence: u64,
}

impl Weather {
    pub fn open(
        cfg: &Value,
        root: &Path,
        h0: u32,
        sources: &mut Sources,
        replay: Option<Sources>,
    ) -> Result<Self, String> {
        let day: u32 = snowpack::h0_text(h0)[..8].parse().unwrap();
        let ims_dates = dates(cfg, h0)?;
        let responses = root.join(text(cfg, "responses")?);
        let upstream = match replay {
            Some(_) => None,
            None => Some(live(&root.join(text(cfg, "live_gibs_cache")?))?),
        };
        let colors = read(&root.join(text(cfg, "gibs_colors")?), 128 << 10)?;
        if snowpack::unhex32(text(cfg, "gibs_colors_sha256")?) != Some(snowpack::sha256(&colors)) {
            return Err("GIBS color map SHA-256 mismatch".into());
        }
        sources.add("gibs_colors", snowpack::sha256(&colors))?;
        let colors: Vec<ColorMap> = serde_json::from_slice(&colors).map_err(|e| e.to_string())?;
        if colors.len() != CLEAR_LAYERS.len()
            || colors.iter().any(|map| {
                map.is_empty()
                    || map.len() > 256
                    || map.windows(2).any(|w| w[0].0 >= w[1].0)
                    || map
                        .iter()
                        .any(|&(rgb, code)| rgb > 0xff_ffff || (101..200).contains(&code))
            })
        {
            return Err("expected a sorted RGB-to-NDSI map for every GIBS layer".into());
        }
        let eccodes = &cfg["eccodes"];
        let path = root.join(text(eccodes, "library")?);
        let defs = root.join(text(eccodes, "definitions")?);
        let want =
            snowpack::unhex32(text(eccodes, "library_sha256")?).ok_or("bad ecCodes SHA-256")?;
        let api = eccodes["api_version"]
            .as_u64()
            .ok_or("missing ecCodes api_version")?;
        let want_defs = snowpack::unhex32(text(eccodes, "definitions_sha256")?)
            .ok_or("bad definitions SHA-256")?;
        let library_path = path.canonicalize().map_err(super::io)?;
        let defs_path = defs.canonicalize().map_err(super::io)?;
        // The CLI opens the pinned decoder at startup, before starting any threads.
        let decoder = unsafe { Eccodes::open(&library_path, api, want, &defs_path) }?;
        if want_defs != decoder.definitions_sha256() {
            return Err("ecCodes definitions SHA-256 mismatch".into());
        }
        verify_dependencies(
            &eccodes["dependencies"],
            &decoder.source_hashes().shared_libraries,
            sources,
        )?;
        sources.add("eccodes_library", decoder.library_sha256())?;
        sources.add("eccodes_definitions", decoder.definitions_sha256())?;
        Ok(Self {
            http: http::Frozen::new(&responses, upstream, replay),
            decoder,
            gfs_last: None,
            day,
            ims_dates,
            ims: None,
            colors,
            tiles: BTreeMap::new(),
            sequence: 0,
        })
    }

    pub fn grid(&mut self, h0: u32, valid: u32, sources: &mut Sources) -> Result<GfsGrid, String> {
        let (cycle, lead) = gfs_source_hour(h0, valid)?;
        let prior = if lead <= 1 {
            None
        } else {
            match self.gfs_last.take() {
                Some((c, p, hour)) if c == cycle && p + 1 == lead => Some(hour),
                _ => Some(self.fetch(cycle, lead - 1, sources)?),
            }
        };
        let hour = self.fetch(cycle, lead, sources)?;
        let grid = hour.quantize(prior.as_ref())?;
        self.gfs_last = Some((cycle, lead, hour));
        let counts = grid.failure_counts();
        eprintln!(
            "GFS {cycle} f{lead:03}, valid {}: {} bad points, {} bad cells ({} sea points, {} sea cells), {} sea SNOD read as 0 mm",
            snowpack::h0_text(valid),
            counts.bad_points,
            counts.bad_cells,
            counts.bad_sea_points,
            counts.bad_sea_cells,
            counts.sea_snod_zero_points
        );
        Ok(grid)
    }

    pub fn finish(&self, out: &Path, sources: &mut Sources) -> Result<(), String> {
        self.decoder.verify_after()?;
        self.http.record(sources)?;
        write_provenance(out, &self.decoder.source_hashes().shared_libraries)
    }

    fn fetch(&mut self, cycle: u32, lead: u8, sources: &mut Sources) -> Result<GfsHour, String> {
        let mut records = Vec::new();
        let hour = fetch_gfs_hour(cycle, lead, &mut self.http, &self.decoder, &mut |v| {
            records.push(v)
        })?;
        record(sources, records)?;
        Ok(hour)
    }

    pub fn observations(
        &mut self,
        cell: &ground::Cell,
        sources: &mut Sources,
    ) -> Result<(Obs, Obs, Obs, u8), String> {
        if !cell.ims.is_empty() && self.ims.is_none() {
            self.ims = Some((
                ims(&mut self.http, self.ims_dates.0, sources)?,
                ims(&mut self.http, self.ims_dates.1, sources)?,
            ));
        }
        let mut today = Obs::default();
        let mut before = Obs::default();
        if let Some((a, b)) = self.ims.as_ref() {
            today = ims_counts(self.ims_dates.0, a.as_ref(), cell)?;
            before = ims_counts(self.ims_dates.1, b.as_ref(), cell)?;
        }
        let pixels = cell
            .gibs
            .iter()
            .map(|p| (u32::from(p.row), p.col))
            .collect::<Vec<_>>();
        let clear = gibs_clear_day(self.day, &pixels, |key| self.tile(key, sources))?;
        let (clear, layer) = match clear {
            Some(clear) => (
                ground::counts(cell, clear.day, &cell.gibs, clear.obs.into_iter())?,
                clear.layer,
            ),
            None => (Obs::default(), 0),
        };
        Ok((today, before, clear, layer))
    }

    fn tile(&mut self, key: GibsKey, sources: &mut Sources) -> Result<Option<GibsTile>, String> {
        self.sequence += 1;
        if let Some((last, tile)) = self.tiles.get_mut(&key) {
            *last = self.sequence;
            return Ok(tile.clone());
        }
        let mut records = Vec::new();
        let tile = fetch_gibs_tile(
            key,
            &mut self.http,
            &self.colors[usize::from(key.layer - 1)],
            &mut |v| records.push(v),
        )?;
        record(sources, records)?;
        if self.tiles.len() >= DECODED_TILES {
            let oldest = *self
                .tiles
                .iter()
                .min_by_key(|(_, (last, _))| *last)
                .unwrap()
                .0;
            self.tiles.remove(&oldest);
        }
        self.tiles.insert(key, (self.sequence, tile.clone()));
        Ok(tile)
    }
}

fn verify_dependencies(
    pins: &Value,
    mapped: &[EccodesLibraryHash],
    sources: &mut Sources,
) -> Result<(), String> {
    for (soname, pin) in pins
        .as_object()
        .ok_or("eccodes.dependencies must be a SONAME-to-SHA-256 object")?
    {
        if soname.is_empty()
            || !soname
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.+-".contains(&b))
        {
            return Err(format!("invalid ecCodes dependency SONAME {soname:?}"));
        }
        let expected = pin
            .as_str()
            .and_then(snowpack::unhex32)
            .ok_or_else(|| format!("invalid ecCodes dependency SHA-256 for {soname}"))?;
        let mut matches = mapped
            .iter()
            .filter(|lib| lib.soname.as_deref() == Some(soname));
        let lib = matches
            .next()
            .ok_or_else(|| format!("ecCodes dependency {soname} is not mapped"))?;
        if matches.next().is_some() {
            return Err(format!("multiple mapped libraries have SONAME {soname}"));
        }
        if lib.sha256 != expected {
            return Err(format!("ecCodes dependency {soname} SHA-256 mismatch"));
        }
        sources.add(&format!("eccodes_dependency:{soname}"), expected)?;
    }
    Ok(())
}

fn write_provenance(out: &Path, mapped: &[EccodesLibraryHash]) -> Result<(), String> {
    let mut provenance = String::new();
    for lib in mapped {
        provenance.push_str(&format!(
            "{} {}\n",
            source_key("eccodes_mapped:", &lib.path),
            snowpack::hex(&lib.sha256)
        ));
    }
    atomic(&out.join("provenance.txt"), provenance.as_bytes())
}

#[cfg(all(feature = "snowpack-live", target_os = "linux"))]
fn live(cache: &Path) -> Result<Box<dyn Transport>, String> {
    Ok(Box::new(http::live::Live::new(cache)?))
}

#[cfg(not(all(feature = "snowpack-live", target_os = "linux")))]
fn live(_: &Path) -> Result<Box<dyn Transport>, String> {
    Err("live transport requires the Linux CI builder with snowpack-live".into())
}

fn dates(cfg: &Value, h0: u32) -> Result<(Option<u32>, Option<u32>), String> {
    let parse = |key: &str| -> Result<Option<(u32, i64)>, String> {
        if cfg[key].is_null() {
            return Ok(None);
        }
        let date = cfg[key].as_u64().and_then(|v| u32::try_from(v).ok());
        let (date, day) = date
            .and_then(|d| Some((d, snowpack::ymd_day(d)?)))
            .ok_or_else(|| format!("invalid {key}"))?;
        let build_day = i64::from(h0 / 24);
        if !(build_day - 3..=build_day).contains(&day) {
            return Err(format!("{key} is outside the observation window"));
        }
        Ok(Some((date, day)))
    };
    let today = parse("ims_today")?;
    let before = parse("ims_before")?;
    if before.is_some_and(|(_, day)| Some(day + 1) != today.map(|(_, day)| day)) {
        return Err("IMS today and before must be consecutive".into());
    }
    Ok((today.map(|t| t.0), before.map(|t| t.0)))
}

fn ims(
    http: &mut impl Transport,
    date: Option<u32>,
    sources: &mut Sources,
) -> Result<Option<ImsWindow>, String> {
    let Some(date) = date else {
        return Ok(None);
    };
    let url = ims_url(date)?;
    let res = http.send(&Request {
        method: Method::Get,
        url: url.clone(),
        range: None,
        if_match: None,
        max_bytes: 64 << 20,
    })?;
    if res.status != 200 {
        return Err(format!("{url}: IMS GET status {}", res.status));
    }
    let mut records = Vec::new();
    let window = read_ims_raster(date, &res.body, &mut |v| records.push(v))?;
    record(sources, records)?;
    Ok(Some(window))
}

fn ims_counts(
    date: Option<u32>,
    raster: Option<&ImsWindow>,
    cell: &ground::Cell,
) -> Result<Obs, String> {
    match (date, raster) {
        (Some(date), Some(raster)) => ground::counts(
            cell,
            date,
            &cell.ims,
            cell.ims.iter().map(|p| {
                raster
                    .at(usize::from(p.row), p.col as usize)
                    .map(snowobs::ims_obs)
                    .unwrap_or(255)
            }),
        ),
        _ => Ok(Obs::default()),
    }
}

fn record(sources: &mut Sources, records: Vec<InputSize>) -> Result<(), String> {
    for v in records {
        sources.add(&v.key, v.sha256)?;
    }
    Ok(())
}

/// A source key for a local path: bytes outside printable ASCII (and '%') percent-encoded.
fn source_key(prefix: &str, path: &Path) -> String {
    let mut key = String::from(prefix);
    for &b in path.as_os_str().as_encoded_bytes() {
        if b.is_ascii_graphic() && b != b'%' {
            key.push(char::from(b));
        } else {
            key.push_str(&format!("%{b:02X}"));
        }
    }
    key
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::assemble::tests::temp;
    use std::fs;

    #[test]
    fn j2c_decoder_pins_are_portable_and_provenance_stays_separate() {
        let a = temp();
        let b = temp();
        let codec = EccodesLibraryHash {
            soname: Some("libopenjp2.so.7".into()),
            path: "/runner-a/libopenjp2.so.2.5.0".into(),
            sha256: [1; 32],
        };
        let system = EccodesLibraryHash {
            soname: Some("libc.so.6".into()),
            path: "/runner-a/libc.so.6".into(),
            sha256: [2; 32],
        };
        let pins = serde_json::json!({ "libopenjp2.so.7": snowpack::hex(&codec.sha256) });
        let mut relocated = codec.clone();
        relocated.path = "/runner-b/renamed-codec.so".into();
        let updated = EccodesLibraryHash {
            path: "/runner-b/libc.so.6".into(),
            sha256: [3; 32],
            ..system.clone()
        };
        for (dir, libs) in [
            (&a.0, [codec.clone(), system]),
            (&b.0, [relocated.clone(), updated]),
        ] {
            let mut sources = Sources::default();
            verify_dependencies(&pins, &libs, &mut sources).unwrap();
            assert_eq!(
                sources.0.keys().collect::<Vec<_>>(),
                &["eccodes_dependency:libopenjp2.so.7"]
            );
            write_provenance(dir, &libs).unwrap();
            sources.write(dir, None).unwrap();
        }
        for name in ["source-files.txt", "sources.txt"] {
            assert_eq!(
                fs::read(a.0.join(name)).unwrap(),
                fs::read(b.0.join(name)).unwrap()
            );
        }
        let provenance = fs::read_to_string(b.0.join("provenance.txt")).unwrap();
        assert!(
            provenance.contains("/runner-b/renamed-codec.so")
                && provenance.contains("/runner-b/libc.so.6")
        );
        assert_ne!(
            provenance,
            fs::read_to_string(a.0.join("provenance.txt")).unwrap()
        );
        assert!(verify_dependencies(&pins, &[], &mut Sources::default())
            .unwrap_err()
            .contains("not mapped"));
        assert!(
            verify_dependencies(&pins, &[codec.clone(), relocated], &mut Sources::default())
                .unwrap_err()
                .contains("multiple mapped libraries")
        );
        let changed = EccodesLibraryHash {
            sha256: [0; 32],
            ..codec
        };
        assert!(
            verify_dependencies(&pins, &[changed], &mut Sources::default())
                .unwrap_err()
                .contains("SHA-256 mismatch")
        );
    }
}
