//! Process lifetime and session names shared with the existing supervisor.
use earth_world::server_flags::lexical::numeric;
use std::{
    fs, io,
    path::{Path, PathBuf},
};

pub(super) use os::Shutdown;

pub(super) fn local_date() -> io::Result<String> {
    let stamp = os::timestamp()?;
    Ok(format!("{}-{}-{}", &stamp[..4], &stamp[4..6], &stamp[6..8]))
}

/// The machine's RAM in decimal GB as the Python server counts it
/// (budget.total_gb), or None if unknown. BNGE_TOTAL_GB takes its place in
/// tests. A container's memory limit counts when it is the smaller.
pub(super) fn installed_gb() -> Option<f64> {
    let text = |key| std::env::var(key).unwrap_or_default();
    if let Some(gb) = numeric(&text("BNGE_TOTAL_GB")).and_then(|v| v.parse().ok()) {
        return Some(gb);
    }
    let physical = os::physical_bytes()? as f64 / 1e9;
    let mode = text("BNGE_CGROUP_MEM").to_ascii_lowercase();
    let limit = if cfg!(windows) || matches!(mode.as_str(), "off" | "0" | "false" | "no") {
        None
    } else {
        let root = Path::new("/sys/fs/cgroup");
        fs::read_to_string("/proc/self/cgroup")
            .ok()
            .and_then(|own| group_limit(&own, root))
    };
    Some(limit.map_or(physical, |bytes| physical.min(bytes as f64 / 1e9)))
}

/// The smallest memory.max of this process's cgroup v2 folder and its parents.
fn group_limit(own: &str, root: &Path) -> Option<u64> {
    let own = own.lines().find_map(|line| line.strip_prefix("0::"))?;
    let folder: PathBuf = root.join(own.trim().trim_start_matches('/'));
    folder
        .ancestors()
        .take_while(|dir| *dir != root && dir.starts_with(root))
        .filter_map(|dir| fs::read_to_string(dir.join("memory.max")).ok())
        .filter_map(|text| text.trim().parse().ok())
        .filter(|&bytes| bytes > 0)
        .min()
}

fn parent_id() -> Option<u32> {
    std::env::var("BNGEARTH_PARENT")
        .ok()?
        .trim()
        .parse()
        .ok()
        .filter(|&pid| pid != 0)
}

/// The game keeps these directory names across reconnects. Reserve the
/// directory exclusively in the caller and retry on a suffix collision.
pub(super) fn session_id() -> io::Result<String> {
    let stamp = os::timestamp()?;
    let mut suffix = [0; 2];
    getrandom::fill(&mut suffix)?;
    Ok(format!("{stamp}-{:02x}{:02x}", suffix[0], suffix[1]))
}

#[cfg(unix)]
mod os {
    use std::{
        io,
        mem::MaybeUninit,
        ptr,
        sync::atomic::{AtomicBool, Ordering},
    };

    static STOP: AtomicBool = AtomicBool::new(false);

    extern "C" fn stop(_: libc::c_int) {
        // No locks, allocations or I/O in the signal handler.
        STOP.store(true, Ordering::Relaxed);
    }

    struct Handler {
        signal: libc::c_int,
        previous: libc::sigaction,
    }

    impl Handler {
        fn install(signal: libc::c_int) -> io::Result<Self> {
            // SAFETY: A zeroed sigaction is a valid starting value. Initialize
            // its mask and one-argument C callback before giving it to libc.
            unsafe {
                let mut action: libc::sigaction = std::mem::zeroed();
                action.sa_sigaction = stop as *const () as libc::sighandler_t;
                action.sa_flags = libc::SA_RESTART;
                let mut previous = MaybeUninit::uninit();
                if libc::sigemptyset(&mut action.sa_mask) != 0
                    || libc::sigaction(signal, &action, previous.as_mut_ptr()) != 0
                {
                    return Err(io::Error::last_os_error());
                }
                Ok(Self {
                    signal,
                    previous: previous.assume_init(),
                })
            }
        }
    }

    impl Drop for Handler {
        fn drop(&mut self) {
            // SAFETY: Restore the action returned for this same signal. This
            // also rolls back SIGTERM if installing SIGINT fails.
            unsafe {
                libc::sigaction(self.signal, &self.previous, ptr::null_mut());
            }
        }
    }

    pub struct Shutdown {
        _terminate: Handler,
        _interrupt: Handler,
        parent: Option<u32>,
    }

    impl Shutdown {
        /// Install once in the server process before starting its workers.
        pub fn install() -> io::Result<Self> {
            Ok(Self {
                _terminate: Handler::install(libc::SIGTERM)?,
                _interrupt: Handler::install(libc::SIGINT)?,
                parent: super::parent_id(),
            })
        }

        pub fn requested(&self) -> bool {
            STOP.load(Ordering::Relaxed)
                || self.parent.is_some_and(|pid| {
                    // SAFETY: getppid takes no pointers and has no preconditions.
                    // A direct launch without the supervisor variable skips this.
                    unsafe { libc::getppid() as u32 != pid }
                })
        }
    }

    pub(super) fn physical_bytes() -> Option<u64> {
        // SAFETY: sysconf takes no pointers. It returns -1 if unknown.
        let (page, pages) = unsafe {
            (
                libc::sysconf(libc::_SC_PAGESIZE),
                libc::sysconf(libc::_SC_PHYS_PAGES),
            )
        };
        u64::try_from(page)
            .ok()?
            .checked_mul(u64::try_from(pages).ok()?)
    }

    pub(super) fn timestamp() -> io::Result<String> {
        // SAFETY: time accepts null. localtime_r writes to our own tm
        // buffer and only initializes it on a non-null return.
        let tm = unsafe {
            let now = libc::time(ptr::null_mut());
            let mut tm = MaybeUninit::uninit();
            if now == -1 || libc::localtime_r(&now, tm.as_mut_ptr()).is_null() {
                return Err(io::Error::last_os_error());
            }
            tm.assume_init()
        };
        Ok(format!(
            "{:04}{:02}{:02}-{:02}{:02}{:02}",
            tm.tm_year + 1900,
            tm.tm_mon + 1,
            tm.tm_mday,
            tm.tm_hour,
            tm.tm_min,
            tm.tm_sec
        ))
    }
}

#[cfg(windows)]
mod os {
    use std::{
        io,
        os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle},
        ptr,
        sync::Mutex,
        time::{Duration, Instant},
    };

    #[repr(C)]
    #[derive(Default)]
    struct LocalTime {
        year: u16,
        month: u16,
        _weekday: u16,
        day: u16,
        hour: u16,
        minute: u16,
        second: u16,
        _millis: u16,
    }

    // MEMORYSTATUSEX from sysinfoapi.h.
    #[repr(C)]
    #[derive(Default)]
    struct MemoryStatus {
        size: u32,
        _load: u32,
        total_physical: u64,
        _others: [u64; 6],
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GlobalMemoryStatusEx(status: *mut MemoryStatus) -> i32;
        fn GetLocalTime(time: *mut LocalTime);
        fn CreateEventW(
            attrs: *mut std::ffi::c_void,
            manual: i32,
            initial: i32,
            name: *const u16,
        ) -> RawHandle;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> RawHandle;
        fn WaitForSingleObject(handle: RawHandle, millis: u32) -> u32;
    }

    fn signaled(handle: &OwnedHandle) -> bool {
        // SAFETY: Borrow a live event or process handle for a nonblocking wait.
        // WAIT_OBJECT_0 alone means success, never a timeout or failed query.
        unsafe { WaitForSingleObject(handle.as_raw_handle(), 0) == 0 }
    }

    enum Parent {
        Direct,
        Exited,
        Watching(OwnedHandle),
        Retry(u32, Instant),
    }

    impl Parent {
        fn open(pid: u32) -> Self {
            const SYNCHRONIZE: u32 = 0x0010_0000;
            const ERROR_INVALID_PARAMETER: i32 = 87;
            // SAFETY: Only request wait rights on a non-inheritable handle.
            let handle = unsafe { OpenProcess(SYNCHRONIZE, 0, pid) };
            if !handle.is_null() {
                // SAFETY: OpenProcess returned a new owned CloseHandle handle.
                Self::Watching(unsafe { OwnedHandle::from_raw_handle(handle) })
            } else if io::Error::last_os_error().raw_os_error() == Some(ERROR_INVALID_PARAMETER) {
                Self::Exited
            } else {
                // Access denied does not establish that the launcher exited.
                Self::Retry(pid, Instant::now() + Duration::from_secs(2))
            }
        }
    }

    pub struct Shutdown {
        event: OwnedHandle,
        parent: Mutex<Parent>,
    }

    impl Shutdown {
        pub fn install() -> io::Result<Self> {
            let name: Vec<u16> = format!(r"Local\BeamNGEarth-stop-{}", std::process::id())
                .encode_utf16()
                .chain([0])
                .collect();
            // SAFETY: The name is NUL-terminated UTF-16. Default security,
            // manual reset, initially clear. Direct launches also accept stop.
            let event = unsafe { CreateEventW(ptr::null_mut(), 1, 0, name.as_ptr()) };
            if event.is_null() {
                return Err(io::Error::last_os_error());
            }
            // SAFETY: CreateEventW returned a new owned CloseHandle handle.
            let event = unsafe { OwnedHandle::from_raw_handle(event) };
            let parent = super::parent_id().map_or(Parent::Direct, Parent::open);
            Ok(Self {
                event,
                parent: Mutex::new(parent),
            })
        }

        pub fn requested(&self) -> bool {
            if signaled(&self.event) {
                return true;
            }
            let mut parent = self.parent.lock().unwrap_or_else(|e| e.into_inner());
            if let Parent::Retry(pid, next) = *parent {
                if Instant::now() >= next {
                    *parent = Parent::open(pid);
                }
            }
            match &*parent {
                Parent::Exited => true,
                Parent::Watching(handle) => signaled(handle),
                _ => false,
            }
        }
    }

    pub(super) fn physical_bytes() -> Option<u64> {
        let mut status = MemoryStatus {
            size: std::mem::size_of::<MemoryStatus>() as u32,
            ..Default::default()
        };
        // SAFETY: The call writes only to this struct of the size it states.
        let known = unsafe { GlobalMemoryStatusEx(&mut status) } != 0;
        known.then_some(status.total_physical)
    }

    pub(super) fn timestamp() -> io::Result<String> {
        let mut t = LocalTime::default();
        // SAFETY: LocalTime is the eight WORD fields of Win32 SYSTEMTIME.
        unsafe { GetLocalTime(&mut t) };
        Ok(format!(
            "{:04}{:02}{:02}-{:02}{:02}{:02}",
            t.year, t.month, t.day, t.hour, t.minute, t.second
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installed_memory_is_known_and_matches_the_kernel() {
        let bytes = os::physical_bytes().unwrap();
        assert!(bytes > 1 << 29);
        #[cfg(target_os = "linux")]
        {
            let text = fs::read_to_string("/proc/meminfo").unwrap();
            let line = text.lines().find(|l| l.starts_with("MemTotal:")).unwrap();
            let kib: u64 = line.split_whitespace().nth(1).unwrap().parse().unwrap();
            assert_eq!(bytes, kib * 1024);
        }
    }

    #[test]
    fn the_tightest_limit_of_the_control_group_counts() {
        let root = std::env::temp_dir().join(format!("earth-cgroup-{}", std::process::id()));
        fs::create_dir_all(root.join("app/game/server")).unwrap();
        let own = "9:name=systemd:/x\n0::/app/game/server\n";
        assert_eq!(group_limit(own, &root), None);
        for (folder, limit) in [
            (".", "1000"), // Python never reads the root folder's either.
            ("app", "6000000000\n"),
            ("app/game", "max\n"),
            ("app/game/server", "8000000000\n"),
        ] {
            fs::write(root.join(folder).join("memory.max"), limit).unwrap();
        }
        assert_eq!(group_limit(own, &root), Some(6_000_000_000));
        assert_eq!(group_limit("0::/\n", &root), None);
        assert_eq!(group_limit("8:pids:/app\n", &root), None);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn session_name_matches_the_game_and_sweeper() {
        let name = super::session_id().unwrap();
        assert_eq!(name.len(), 20);
        for (i, byte) in name.bytes().enumerate() {
            assert!(match i {
                8 | 15 => byte == b'-',
                16.. => byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte),
                _ => byte.is_ascii_digit(),
            });
        }
    }
}
