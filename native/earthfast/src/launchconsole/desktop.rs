//! Windows calls used after launcher startup. No Python objects or callbacks
//! reach User32, including while the update dialog runs its message loop.
use std::ptr::null_mut;
use windows_sys::core::{s, w};
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM},
    System::{
        Console::GetConsoleProcessList,
        LibraryLoader::{GetModuleHandleW, GetProcAddress},
    },
    UI::WindowsAndMessaging::{
        EnumWindows, GetWindowThreadProcessId, IsWindowVisible, MessageBoxW, IDYES,
        MB_ICONQUESTION, MB_SETFOREGROUND, MB_TOPMOST, MB_YESNO,
    },
};

pub fn console_count() -> i32 {
    let mut ids = [0u32; 8];
    // SAFETY: the capacity is in process IDs, not bytes. Only the returned
    // count is needed, even if it exceeds the buffer length.
    unsafe { GetConsoleProcessList(ids.as_mut_ptr(), ids.len() as u32) as i32 }
}

pub fn wine() -> bool {
    // SAFETY: ntdll is already resident for the life of the process. Borrow
    // its handle and check for the export without loading or invoking it.
    unsafe {
        let module = GetModuleHandleW(w!("ntdll.dll"));
        !module.is_null() && GetProcAddress(module, s!("wine_get_version")).is_some()
    }
}

struct Search<'a> {
    candidates: &'a [u32],
    found: bool,
}

unsafe extern "system" fn visit(window: HWND, context: LPARAM) -> i32 {
    // SAFETY: visible() keeps its stack frame and immutable PID slice alive.
    // EnumWindows invokes us synchronously, once per top-level window.
    if unsafe { IsWindowVisible(window) } != 0 {
        let mut pid = 0;
        unsafe { GetWindowThreadProcessId(window, &mut pid) };
        let search = unsafe { &mut *(context as *mut Search<'_>) };
        if search.candidates.contains(&pid) {
            search.found = true;
            return 0;
        }
    }
    1
}

pub fn visible(candidates: &[u32]) -> bool {
    let mut search = Search {
        candidates,
        found: false,
    };
    // SAFETY: no callback or pointer survives EnumWindows. Zero can also
    // mean our callback stopped the walk, so read the recorded match.
    unsafe { EnumWindows(Some(visit), std::ptr::addr_of_mut!(search) as LPARAM) };
    search.found
}

pub fn update_question(text: &str, title: &str) -> bool {
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<_>>();
    let (message, caption) = (wide(text), wide(title));
    // SAFETY: both NUL-terminated buffers live through the synchronous call.
    // Preserve the launcher's behavior on a zero result. Only IDYES opts in.
    unsafe {
        MessageBoxW(
            null_mut(),
            message.as_ptr(),
            caption.as_ptr(),
            MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND | MB_TOPMOST,
        ) == IDYES
    }
}
