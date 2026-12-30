//! Platform calls for machine memory. The cgroup helpers can also read a supplied
//! hierarchy, including a test directory on Windows.
use super::System;
pub(super) struct Machine;

impl System for Machine {
    fn read(&self, path: &str) -> Option<String> {
        #[cfg(windows)]
        if path.starts_with("/proc/") {
            return None;
        }
        std::fs::read_to_string(path).ok()
    }

    #[cfg(unix)]
    fn pages(&self) -> Option<(i64, i64)> {
        // No buffers or handles are passed to sysconf.
        let size = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
        let count = unsafe { libc::sysconf(libc::_SC_PHYS_PAGES) };
        Some((size as i64, count as i64))
    }
    #[cfg(not(unix))]
    fn pages(&self) -> Option<(i64, i64)> {
        None
    }

    fn zram(&self) -> Vec<String> {
        let Ok(entries) = std::fs::read_dir("/sys/block") else {
            return vec![];
        };
        entries
            .flatten()
            .filter_map(|entry| {
                let name = entry.file_name();
                if !name.to_str()?.starts_with("zram") {
                    return None;
                }
                let stat = entry.path().join("mm_stat");
                stat.symlink_metadata().ok()?;
                Some(stat.to_str()?.to_owned())
            })
            .collect()
    }

    #[cfg(windows)]
    fn windows(&self) -> Option<(u64, u64)> {
        use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
        let mut data = MEMORYSTATUSEX {
            dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
            ..Default::default()
        };
        // The API requires the structure size and writes only into this live buffer.
        if unsafe { GlobalMemoryStatusEx(&mut data) } == 0 {
            return None;
        }
        Some((data.ullTotalPhys, data.ullAvailPhys))
    }
    #[cfg(not(windows))]
    fn windows(&self) -> Option<(u64, u64)> {
        None
    }
}

#[test]
#[cfg(any(target_os = "linux", windows))]
fn machine_has_memory() {
    assert!(
        super::physical(&Machine, || Ok::<_, ()>(None))
            .unwrap()
            .unwrap()
            > 0.
    );
    assert!(
        super::available(&Machine, || Ok::<_, ()>(None))
            .unwrap()
            .unwrap()
            >= 0.
    );
}
