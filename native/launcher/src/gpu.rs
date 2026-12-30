//! Linux hybrid graphics selection. No adapter initialization and no process
//! environment changes. The caller applies the result after launch options.
use std::fs;
use std::path::Path;

#[derive(Debug)]
pub struct Card {
    pub vendor: String,
    pub boot: bool,
    pub vram: i128,
    pub driver: String,
}

fn card(dir: &Path) -> Option<Card> {
    let field = |name: &str| fs::read_to_string(dir.join(name)).ok();
    if !field("class")?.trim().starts_with("0x03") {
        return None;
    }
    let vendor = match field("vendor")?.trim().to_ascii_lowercase().as_str() {
        "0x10de" => "nvidia",
        "0x1002" => "amd",
        "0x8086" => "intel",
        _ => "other",
    };
    let boot = field("boot_vga").is_some_and(|s| s.trim() == "1");
    let vram = ["mem_info_vram_size", "mem_info_vram_total"]
        .into_iter()
        .find_map(|name| field(name)?.trim().parse().ok())
        .unwrap_or(0);
    // Like realpath(strict=False), keep the basename even for an unbound
    // device or a symlink whose target disappeared during the scan.
    let link = dir.join("driver");
    let driver = link
        .canonicalize()
        .or_else(|_| fs::read_link(&link))
        .unwrap_or(link);
    let driver = driver
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    Some(Card {
        vendor: vendor.into(),
        boot,
        vram,
        driver,
    })
}

/// Match the previous card[0-9]* glob, in lexical order. A missing DRM
/// directory and partially populated, non-PCI devices are normal.
pub fn scan(root: &Path) -> Vec<Card> {
    let Ok(entries) = fs::read_dir(root) else {
        return Vec::new();
    };
    let mut paths = entries
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name();
            let number = name.to_str()?.strip_prefix("card")?.as_bytes().first()?;
            number.is_ascii_digit().then(|| entry.path())
        })
        .collect::<Vec<_>>();
    paths.sort_unstable();
    paths
        .iter()
        .filter_map(|dir| card(&dir.join("device")))
        .collect()
}

fn gb(n: i128) -> String {
    if n == 0 {
        "unknown".into()
    } else {
        format!("{:.1} GB", n as f64 / (1u64 << 30) as f64)
    }
}

pub type Variables = &'static [(&'static str, &'static str)];
pub type Plan = (Variables, String);

/// Resolve a Linux session once, before starting its children. Check in
/// launcher.py STEER_VARS order. Empty values do not opt out, but "0" does.
pub fn session(
    mode: &str,
    mut is_set: impl FnMut(&str) -> bool,
    devices: impl FnOnce() -> Vec<Card>,
) -> Plan {
    let existing = [
        "DRI_PRIME",
        "__NV_PRIME_RENDER_OFFLOAD",
        "__GLX_VENDOR_LIBRARY_NAME",
        "MESA_VK_DEVICE_SELECT",
        "VK_DRIVER_FILES",
        "VK_ICD_FILENAMES",
    ]
    .into_iter()
    .find(|key| is_set(key));
    preflight(mode, existing).unwrap_or_else(|| choose(mode, &devices()))
}

const PRIME: &[(&str, &str)] = &[
    ("__NV_PRIME_RENDER_OFFLOAD", "1"),
    ("__GLX_VENDOR_LIBRARY_NAME", "nvidia"),
];
const MESA: &[(&str, &str)] = &[("DRI_PRIME", "1")];

/// Driver or player settings always take precedence, even in "off" mode.
pub fn preflight(mode: &str, existing: Option<&str>) -> Option<Plan> {
    match existing {
        Some(key) => Some((
            &[],
            format!("{key} is set already: the player steers, nothing done"),
        )),
        None if mode == "off" => Some((&[], String::new())),
        None => None,
    }
}

pub fn choose(mode: &str, cards: &[Card]) -> Plan {
    let Some(first) = cards.first() else {
        return (&[], "no GPU seen: nothing to steer".into());
    };
    if cards.len() == 1 {
        return (&[], "one GPU: nothing to steer".into());
    }
    let boot = cards.iter().find(|c| c.boot).unwrap_or(first);
    let nvidia = |c: &Card| c.vendor == "nvidia" && c.driver == "nvidia";
    if cards.iter().any(nvidia) {
        if nvidia(boot) && mode != "discrete" {
            return (
                &[],
                "the default GPU is the NVIDIA one already: nothing to steer".into(),
            );
        }
        let mut note = "NVIDIA PRIME render offload: the game renders on the NVIDIA GPU".to_owned();
        if nvidia(boot) {
            note.push_str(" (--gpu discrete; the default GPU is the NVIDIA one already)");
        }
        return (PRIME, note);
    }
    // Python max() keeps the first equal maximum. Iterator::max_by_key
    // would keep the last, changing the vendor named in the diagnostic.
    let big = cards
        .iter()
        .fold(first, |best, c| if c.vram > best.vram { c } else { best });
    if big.vram <= boot.vram {
        if mode == "discrete" && big.vram == 0 && boot.vram == 0 {
            return (
                MESA,
                "DRI_PRIME=1 (--gpu discrete; the drivers do not say which GPU has more VRAM)"
                    .into(),
            );
        }
        return (
            &[],
            if big.vram != 0 {
                "the default GPU has the most VRAM: nothing to steer".into()
            } else {
                "cannot tell which GPU has more VRAM: nothing steered (set DRI_PRIME=1, or --gpu discrete)".into()
            },
        );
    }
    (
        MESA,
        format!(
            "DRI_PRIME=1: the game renders on the {} GPU ({}; the default {} one has {})",
            big.vendor,
            gb(big.vram),
            boot.vendor,
            gb(boot.vram)
        ),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    fn make(vendor: &str, boot: bool, vram: i128, driver: &str) -> Card {
        Card {
            vendor: vendor.into(),
            boot,
            vram,
            driver: driver.into(),
        }
    }
    #[test]
    fn first_equal_max_wins() {
        let cards = [
            make("amd", false, 8 << 30, "amdgpu"),
            make("intel", false, 8 << 30, "i915"),
            make("other", true, 1 << 28, ""),
        ];
        let (vars, msg) = choose("auto", &cards);
        assert_eq!(vars, MESA);
        assert!(msg.contains("the amd GPU (8.0 GB; the default other one has 0.2 GB)"));
    }
    #[test]
    fn only_proprietary_nvidia_uses_prime() {
        let mut cards = [
            make("intel", true, 0, ""),
            make("nvidia", false, 4 << 30, "nouveau"),
        ];
        assert_eq!(choose("auto", &cards).0, MESA);
        cards[1].driver = "nvidia".into();
        assert_eq!(choose("auto", &cards).0, PRIME);
    }
    #[test]
    fn player_preferences_and_off_skip_device_access() {
        for mode in ["auto", "off", "discrete"] {
            let mut checked = Vec::new();
            let (vars, note) = session(
                mode,
                |key| {
                    checked.push(key.to_owned());
                    key.starts_with("__")
                },
                || panic!("unexpected DRM scan"),
            );
            assert_eq!(checked, ["DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD"]);
            assert!(vars.is_empty());
            assert!(note.starts_with("__NV_PRIME_RENDER_OFFLOAD "));
        }
        assert_eq!(
            session("off", |_| false, || panic!("unexpected DRM scan")),
            (&[][..], String::new())
        );
    }

    #[test]
    fn unknown_memory_only_forces_offload_on_request() {
        let devices = || {
            vec![
                make("intel", true, 0, "i915"),
                make("amd", false, 0, "amdgpu"),
            ]
        };
        assert!(session("auto", |_| false, devices).0.is_empty());
        assert_eq!(session("discrete", |_| false, devices).0, MESA);
    }

    #[test]
    fn explicit_setting_precedes_off() {
        assert!(preflight("off", Some("VK_DRIVER_FILES"))
            .unwrap()
            .1
            .starts_with("VK_DRIVER_FILES"));
        assert_eq!(preflight("off", None).unwrap().1, "");
        assert!(preflight("auto", None).is_none());
    }
}
