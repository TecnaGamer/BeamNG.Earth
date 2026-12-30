//! Operations on this process only. No handle or PID crosses the module boundary.
use std::io;

pub(super) const GLIBC: bool = cfg!(all(target_os = "linux", target_env = "gnu"));

pub(super) fn option(key: i32, value: i32) {
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    // SAFETY: only glibc integer options and fixed limits from configure().
    unsafe {
        libc::mallopt(key, value);
    }
    #[cfg(not(all(target_os = "linux", target_env = "gnu")))]
    let _ = (key, value);
}

pub(super) fn trim() {
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    // SAFETY: malloc_trim is thread safe and accepts zero padding.
    unsafe {
        libc::malloc_trim(0);
    }
}

pub(super) fn nice(delta: i32) -> io::Result<()> {
    #[cfg(target_os = "linux")]
    // SAFETY: errno is thread local. A successful nice can also return -1.
    unsafe {
        *libc::__errno_location() = 0;
        if libc::nice(delta) == -1 && *libc::__errno_location() != 0 {
            return Err(io::Error::last_os_error());
        }
    }
    #[cfg(not(target_os = "linux"))]
    let _ = delta;
    Ok(())
}

#[cfg(windows)]
pub(super) fn compact() {
    use windows_sys::Win32::System::Memory::{GetProcessHeaps, HeapCompact};
    // SAFETY: the first call queries the size. The second gets a buffer
    // of exactly that many handles. Never walk past it if a heap appeared.
    unsafe {
        let size = GetProcessHeaps(0, std::ptr::null_mut()).max(1);
        let mut handles = Vec::new();
        if handles.try_reserve_exact(size as usize).is_err() {
            return;
        }
        handles.resize(size as usize, std::ptr::null_mut());
        let used = GetProcessHeaps(size, handles.as_mut_ptr()).min(size);
        for heap in handles.into_iter().take(used as usize) {
            if !heap.is_null() {
                HeapCompact(heap, 0);
            }
        }
    }
}
#[cfg(not(windows))]
pub(super) fn compact() {}

pub(super) fn below_normal() -> bool {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::Threading::{
            GetCurrentProcess, SetPriorityClass, BELOW_NORMAL_PRIORITY_CLASS,
        };
        // SAFETY: pseudo-handle for this process, never owned.
        unsafe { SetPriorityClass(GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS) != 0 }
    }
    #[cfg(not(windows))]
    {
        false
    }
}

pub(super) fn raise_thread() -> bool {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_ABOVE_NORMAL,
        };
        // SAFETY: pseudo-handle for this thread, never owned.
        unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL) != 0 }
    }
    #[cfg(not(windows))]
    {
        false
    }
}
