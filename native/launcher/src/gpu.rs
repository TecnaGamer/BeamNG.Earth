//! The graphics card of a session. The rules are the Python launcher's own
//! (native/earthfast/src/launchgpu/core.rs).
#[path = "../../earthfast/src/launchgpu/core.rs"]
mod core;
pub use core::*;

pub type Variables = &'static [(&'static str, &'static str)];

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

#[cfg(test)]
mod tests {
    use super::*;
    const MESA: &[(&str, &str)] = &[("DRI_PRIME", "1")];
    fn make(vendor: &str, boot: bool, vram: i128, driver: &str) -> Card {
        Card {
            vendor: vendor.into(),
            boot,
            vram,
            driver: driver.into(),
        }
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
}
