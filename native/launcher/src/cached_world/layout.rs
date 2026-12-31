//! Read only the selected offline pack namespace. Never guess a pin by
//! enumerating release folders or substitute tiles from another filter.
use super::invalid;
use earth_world_host::elevation::{canada::covers, mirror::Roots};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    ffi::OsString,
    fs::File,
    io::{self, Read},
    path::{Path, PathBuf},
};

const MAX_SWITCH: u64 = 256 * 1024;
const CLASS12: &str = env!("EARTH_CLASS12_SHA");
const CLASS_RELEASE: &str = "0.0.13";

fn release_ok(rel: &str) -> bool {
    let bytes = rel.as_bytes();
    (1..=64).contains(&bytes.len())
        && bytes[0].is_ascii_digit()
        && !bytes.iter().all(u8::is_ascii_digit)
        && bytes
            .iter()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(c))
        && !rel.contains("..")
}

// Keep dem._source_cache_id's compact JSON, including float spelling and
// the digest of server/data/class12.bin only for the matching release.
pub(super) fn namespace(release: &str) -> String {
    let class = (release == CLASS_RELEASE).then_some(CLASS12);
    let inputs = (
        "mt-packs",
        release,
        class,
        96,
        400.,
        2.,
        0.35,
        45.,
        600.,
        150.,
        90.,
        40.,
        [35., 55.],
    );
    let bytes = serde_json::to_vec(&inputs).expect("finite source settings");
    format!("{:x}", Sha256::digest(bytes))[..16].to_owned()
}

fn read_switch(path: &Path) -> Option<Value> {
    let input = File::open(path).ok()?;
    let meta = input.metadata().ok()?;
    if !meta.is_file() || meta.len() > MAX_SWITCH {
        return None;
    }
    let mut doc = Vec::with_capacity(meta.len() as usize);
    input.take(MAX_SWITCH + 1).read_to_end(&mut doc).ok()?;
    if doc.len() as u64 > MAX_SWITCH {
        return None;
    }
    serde_json::from_slice(&doc).ok()
}

#[cfg(feature = "snowpack-reader")]
pub(super) fn cached_snow(path: &Path) -> bool {
    read_switch(path).is_some_and(|value| {
        let snow = &value["snowpack"];
        snow["enabled"] == true && snow["version"] == "v1"
    })
}

fn switch_release(parsed: &Value) -> Option<String> {
    let packs = parsed.get("dem")?.get("bngmt")?;
    let enabled = match packs.get("enabled")? {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        Value::Object(m) => !m.is_empty(),
        Value::Array(a) => !a.is_empty(),
    };
    enabled.then(|| packs.get("release")?.as_str().map(str::to_owned))?
}

#[derive(Clone)]
pub(super) struct Layout {
    base: PathBuf,
    hk: Option<PathBuf>,
    original: Option<PathBuf>,
    canada_bias: bool,
    canada_fine: bool,
    classified: bool,
}

/// The release of the tile packs, pinned or from the cached switch file.
pub(super) fn release(cache: &Path, env: impl Fn(&str) -> Option<OsString>) -> io::Result<String> {
    release_of(|| read_switch(&cache.join("cdn/cdn.json")), env)
}

/// The same from a switch file that was read before.
pub(super) fn release_of(
    switch: impl FnOnce() -> Option<Value>,
    env: impl Fn(&str) -> Option<OsString>,
) -> io::Result<String> {
    let pin = env("BNGE_DEM_CDN").map(OsString::into_string).transpose();
    // The offline switch can be stale. An explicit setting, even
    // 'off', overrides the cached switch just as in server startup.
    let release = pin
        .map_err(|_| invalid("BNGE_DEM_CDN"))?
        .or_else(|| switch_release(&switch()?))
        .ok_or_else(|| invalid("no cached pack release, set BNGE_DEM_CDN or BNGE_PINNED_DEM"))?;
    let release = release.trim();
    if !release_ok(release) {
        return Err(invalid(
            "offline terrain requires a valid pinned pack release",
        ));
    }
    Ok(release.to_owned())
}

impl Layout {
    #[cfg(any(test, feature = "bundled-mod"))]
    pub(super) fn resolve(
        cache: &Path,
        env: impl Fn(&str) -> Option<OsString>,
    ) -> io::Result<Self> {
        Self::resolve_with(cache, env, false)
    }

    /// With `fetch` the survey need not be there yet.
    pub(super) fn resolve_with(
        cache: &Path,
        env: impl Fn(&str) -> Option<OsString>,
        fetch: bool,
    ) -> io::Result<Self> {
        let text = |key: &str| {
            env(key)
                .map(|s| s.into_string().map_err(|_| invalid(key)))
                .transpose()
        };
        let endpoint = text("BNE_MT_ENDPOINT")?.unwrap_or_default();
        if !matches!(
            endpoint.trim().to_ascii_lowercase().as_str(),
            "" | "off" | "false" | "no" | "0"
        ) {
            return Err(invalid(
                "endpoint sessions require the elevation answer ledger",
            ));
        }
        let layout = if let Some(root) = env("BNGE_PINNED_DEM") {
            Self {
                base: root.into(),
                hk: None,
                original: None,
                canada_bias: false,
                canada_fine: false,
                classified: false,
            }
        } else {
            if text("BNGE_DEM_MIRROR_ZSTD")?.as_deref() == Some("0")
                || text("BNGE_DEM_MIRROR_MB")?.is_some_and(|n| {
                    !n.is_empty() && !n.trim().parse::<f64>().is_ok_and(|n| n > 0.)
                })
            {
                return Err(invalid(
                    "offline terrain requires the compressed elevation mirror",
                ));
            }
            let release = release(cache, &env)?;
            let hr = text("BNE_HRDEM")?.as_deref() != Some("0");
            let mut suffix = String::new();
            if hr && text("BNE_LIDARBC")?.as_deref() == Some("1") {
                suffix.push('b');
            }
            if hr && text("BNE_HRDEM_NEAR")?.as_deref() == Some("1") {
                suffix.push('n');
            }
            let dir = std::path::absolute(cache)?
                .join("dem/decoded/v5m3")
                .join(namespace(&release));
            Self {
                base: dir.join(format!("g1{suffix}")),
                original: Some(
                    std::path::absolute(cache)?
                        .join("dem/mapterhorn")
                        .join(release_dir(&release)),
                ),
                canada_bias: hr,
                canada_fine: !suffix.is_empty(),
                classified: release == CLASS_RELEASE,
                hk: (text("BNE_HKDTM")?.as_deref() != Some("off"))
                    .then(|| dir.join(format!("g1h{suffix}"))),
            }
        };
        if !layout.base.is_absolute()
            || !(fetch
                || layout.base.join("10").is_dir()
                || layout
                    .original
                    .as_ref()
                    .is_some_and(|p| p.join("10").is_dir()))
        {
            return Err(invalid(
                "the selected elevation directory must be absolute and contain the zoom 10 survey",
            ));
        }
        Ok(layout)
    }
}

// mtrelease.release_dir escapes capitals and a terminal dot so distinct
// pins remain distinct on case-insensitive Windows filesystems.
fn release_dir(pin: &str) -> String {
    use std::fmt::Write;
    let mut dir = String::with_capacity(pin.len());
    for (i, b) in pin.bytes().enumerate() {
        if b.is_ascii_uppercase() || (b == b'.' && i + 1 == pin.len()) {
            write!(dir, "%{b:02X}").unwrap();
        } else {
            dir.push(char::from(b));
        }
    }
    dir
}

impl Roots for Layout {
    fn lidar12(&self, x: i64, y: i64) -> Option<bool> {
        if !self.classified {
            return None;
        }
        match super::survey::class12(x, y)? {
            1 => Some(false),
            2 | 3 => Some(true),
            _ => None,
        }
    }
    fn probe_radius(&self, y: i64) -> Option<u8> {
        super::survey::radius(y)
    }
    fn survey_rounds(&self, x: i64, y: i64) -> Option<u8> {
        if self.classified {
            super::survey::rounds(x, y)
        } else {
            None
        }
    }

    fn raw_directory(&self, z: u32, x: i64, y: i64) -> Option<&Path> {
        let raw = self.original.as_deref()?;
        // Canada's data start at zoom 12, Hong Kong's at zoom 15.
        if z < 12 {
            return Some(raw);
        }
        if !(12..=16).contains(&z) || self.directory(z, x, y) != self.base {
            return None;
        }
        // Do not publish raw elevations where regional bias or a fine
        // correction could be needed, even when those files are absent.
        // The bias has the outline of Canadian HRDEM. The fine options also
        // ask for BC lidar, beyond the outline too: a box encloses both.
        let n = 1_i64 << z;
        let canada = if self.canada_fine {
            (x + 1) * 10 > n && x * 100 < 36 * n && y * 100 < 39 * n && (y + 1) * 100 > 24 * n
        } else {
            self.canada_bias && z < 15 && covers(z, x, y)
        };
        if canada {
            return None;
        }
        Some(raw)
    }

    fn directory(&self, z: u32, x: i64, y: i64) -> &Path {
        // hkdtm.covers uses strict overlap with the SAR bounds
        // (22.13,113.82)..(22.57,114.45) starting at z15. These are
        // the inclusive Web Mercator tile ranges up to the launcher's z16 cap.
        let covered = match z {
            15 => (26744..=26801).contains(&x) && (14274..=14317).contains(&y),
            16 => (53488..=53602).contains(&x) && (28548..=28635).contains(&y),
            _ => false,
        };
        if covered {
            if let Some(root) = &self.hk {
                return root;
            }
        }
        &self.base
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn dev_pack_names_and_release_validation() {
        for (release, id) in [
            ("0.0.13", "f858b3afb604ec39"),
            ("0.0.14", "20be3e5734152f9a"),
            ("12A.", "42f18eba30f55879"),
            ("9b_b-ef.F", "6e693f86009febb6"),
        ] {
            assert!(release_ok(release));
            assert_eq!(namespace(release), id);
        }
        let limit = format!("1v{}", "X".repeat(62));
        assert!(release_ok(&limit));
        assert_eq!(namespace(&limit), "debc6871e4cd3f4b");
        assert!(!release_ok(&(limit + "x")));
        for bad in ["", "123", "off", "0..1", "1/a", "v1", "1\u{2007}", "1é"] {
            assert!(!release_ok(bad));
        }
    }
    #[test]
    fn regional_edges_match_dev() {
        let roots = Layout {
            base: "normal".into(),
            hk: Some("regional".into()),
            original: Some("raw".into()),
            canada_bias: true,
            canada_fine: true,
            classified: true,
        };
        for (z, w, e, n, s) in [
            (15, 26744, 26801, 14274, 14317),
            (16, 53488, 53602, 28548, 28635),
        ] {
            for x in w - 1..=e + 1 {
                for y in n - 1..=s + 1 {
                    let name = if x >= w && x <= e && y >= n && y <= s {
                        "regional"
                    } else {
                        "normal"
                    };
                    assert_eq!(roots.directory(z, x, y), Path::new(name));
                }
            }
        }
        assert_eq!(roots.directory(14, 13385, 7150), Path::new("normal"));
        assert_eq!(roots.survey_rounds(302, 384), Some(10));
        assert_eq!(release_dir("12A."), "12%41%2E");
        assert_eq!(release_dir("1A.b-C"), "1%41.b-%43");
        assert!(roots.raw_directory(15, 26769, 14300).is_none());
        assert!(roots.raw_directory(13, 1310, 2803).is_none());
        assert!(roots.raw_directory(16, 10480, 22424).is_none());
        assert!(roots.raw_directory(12, 2048, 2048).is_some());
        assert!(roots.raw_directory(12, 655, 1401).is_none());
        assert_eq!(
            roots.raw_directory(16, 32768, 32768),
            Some(Path::new("raw"))
        );
    }

    #[test]
    fn only_the_fine_options_keep_the_box_around_canada() {
        let raw = |canada_bias, canada_fine, z, x, y| {
            let roots = Layout {
                base: "normal".into(),
                hk: None,
                original: Some("raw".into()),
                canada_bias,
                canada_fine,
                classified: true,
            };
            roots.raw_directory(z, x, y).is_some()
        };
        // Tiles of zoom 12: Boston, Seattle, Toronto, the last one that the
        // outline has near Burlington, and the next one south of it.
        for (x, y, outside) in [
            (1239, 1514, true),
            (656, 1430, true),
            (1144, 1494, false),
            (1215, 1475, false),
            (1215, 1476, true),
        ] {
            for z in 12..=16 {
                let (x, y) = (x << (z - 12), y << (z - 12));
                assert_eq!(raw(true, false, z, x, y), outside || z > 14, "{z} {x} {y}");
                assert!(raw(false, false, z, x, y));
                assert!(!raw(true, true, z, x, y));
            }
        }
        // At zoom 13 the tile itself counts, not the one of zoom 12 above it.
        assert!(!raw(true, false, 12, 1275, 1474));
        assert!(!raw(true, false, 13, 2550, 2948));
        assert!(raw(true, false, 13, 2550, 2949));
        // The edges of the box: 144 W, 50.4 W, 67.4 N and 36.9 N.
        for z in 12..=16 {
            let n = 1_i64 << z;
            let (w, e, t, b) = (n / 10, (36 * n - 1) / 100, 24 * n / 100, (39 * n - 1) / 100);
            for (x, y, inside) in [
                (w, t, true),
                (e, b, true),
                (w - 1, t, false),
                (w, t - 1, false),
                (e + 1, b, false),
                (e, b + 1, false),
            ] {
                assert_eq!(raw(true, true, z, x, y), !inside, "{z} {x} {y}");
            }
        }
    }

    #[test]
    fn coarse_tiles_have_originals_everywhere() {
        let roots = Layout {
            base: "normal".into(),
            hk: Some("regional".into()),
            original: Some("raw".into()),
            canada_bias: true,
            canada_fine: true,
            classified: true,
        };
        // Toronto and Hong Kong.
        for (x, y) in [(1144, 1496), (3346, 1786)] {
            for z in 0..12 {
                let raw = roots.raw_directory(z, x >> (12 - z), y >> (12 - z));
                assert_eq!(raw, Some(Path::new("raw")), "zoom {z}");
            }
        }
        assert!(roots.raw_directory(12, 1144, 1496).is_none());
    }

    #[test]
    fn explicit_pack_overrides_switch_and_invalid_pins_cannot_fall_back() {
        use std::fs;
        let cache = std::env::temp_dir().join(format!(
            "earth-mirror-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let switch = cache.join("cdn/cdn.json");
        fs::create_dir_all(switch.parent().unwrap()).unwrap();
        let root = cache.join("dem/decoded/v5m3/20be3e5734152f9a/g1");
        fs::create_dir_all(root.join("10")).unwrap();
        fs::write(
            &switch,
            br#"{"dem":{"bngmt":{"enabled":true,"release":"0.0.13"}}}"#,
        )
        .unwrap();
        let select = |vars: &[(&str, &str)]| {
            Layout::resolve(&cache, |key| {
                vars.iter()
                    .find(|(k, _)| *k == key)
                    .map(|(_, v)| OsString::from(v))
            })
        };
        assert!(select(&[]).is_err());
        let pin = ("BNGE_DEM_CDN", "0.0.14");
        let result = select(&[
            pin,
            ("BNE_HRDEM", "0"),
            ("BNE_LIDARBC", "1"),
            ("BNE_HRDEM_NEAR", "1"),
            ("BNE_HKDTM", "off"),
        ])
        .unwrap();
        assert_eq!(result.directory(15, 26769, 14300), root);
        assert_eq!(result.survey_rounds(302, 384), None);
        assert!(select(&[pin, ("BNE_MT_ENDPOINT", "s0000000000000000")]).is_err());
        assert!(select(&[pin, ("BNGE_DEM_MIRROR_MB", "0")]).is_err());
        assert!(select(&[pin, ("BNGE_DEM_MIRROR_ZSTD", "0")]).is_err());
        let mut data = br#"{"dem":{"bngmt":{"enabled":true,"release":"0.0.14"}}}"#.to_vec();
        data.resize(MAX_SWITCH as usize, b' ');
        fs::write(&switch, &data).unwrap();
        assert_eq!(select(&[]).unwrap().base, root);
        assert!(select(&[("BNGE_DEM_CDN", "off")]).is_err());
        data.push(b' ');
        fs::write(&switch, data).unwrap();
        assert!(select(&[]).is_err());
        fs::write(
            &switch,
            br#"{"dem":{"bngmt":{"enabled":false,"release":"0.0.14"}}}"#,
        )
        .unwrap();
        assert!(select(&[]).is_err());
        fs::remove_dir_all(cache).unwrap();
    }

    #[cfg(feature = "snowpack-reader")]
    #[test]
    fn snow_switch_requires_boolean_and_exact_supported_version() {
        use std::fs;
        let path = std::env::temp_dir().join(format!(
            "earth-snow-switch-{}-{}",
            std::process::id(),
            std::time::UNIX_EPOCH.elapsed().unwrap().as_nanos()
        ));
        fs::File::create_new(&path).unwrap();
        for wrong in [
            r#"{"enabled":1,"version":"v1"}"#,
            r#"{"enabled":"true","version":"v1"}"#,
            r#"{"enabled":true,"version":"V1"}"#,
            r#"{"enabled":true,"version":"v1 "}"#,
            r#"{"enabled":true}"#,
            "null",
            "true",
            "[]",
            "{",
        ] {
            fs::write(&path, format!(r#"{{"snowpack":{wrong}}}"#)).unwrap();
            assert!(!cached_snow(&path), "{wrong}");
        }
        let mut body = br#"{"snowpack":{"enabled":true,"version":"v1"}}"#.to_vec();
        body.resize(MAX_SWITCH as usize, b' ');
        fs::write(&path, &body).unwrap();
        assert!(cached_snow(&path));
        body.push(b' ');
        fs::write(&path, body).unwrap();
        assert!(!cached_snow(&path));
        fs::remove_file(path).unwrap();
    }
}
