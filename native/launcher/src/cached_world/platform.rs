//! Process lifetime and session names shared with the existing supervisor.
use std::io;

pub(super) use os::Shutdown;

pub(super) fn local_date() -> io::Result<String> {
    let stamp = os::timestamp()?;
    Ok(format!("{}-{}-{}", &stamp[..4], &stamp[4..6], &stamp[6..8]))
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

    #[link(name = "kernel32")]
    unsafe extern "system" {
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
