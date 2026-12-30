//! A modal Win32 dialog on its own UI thread (the helper's main thread).
use super::{Event, Question, State};
use std::{
    cell::{Cell, OnceCell},
    ptr::null_mut,
    time::Instant,
};
use windows_sys::Win32::{
    Foundation::{CloseHandle, HANDLE, HWND, WAIT_TIMEOUT},
    System::{
        LibraryLoader::GetModuleHandleW,
        Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE},
    },
    UI::{
        Controls::{IsDlgButtonChecked, BST_CHECKED},
        Input::KeyboardAndMouse::{EnableWindow, SetFocus},
        WindowsAndMessaging::*,
    },
};

const BODY: i32 = 100;
const SURE: i32 = 101;
const YES: i32 = 102;
const TIMER: usize = 1;

// Standard DLGTEMPLATE followed by four DWORD-aligned DLGITEMTEMPLATEs.
// No resource compiler. No player data in the template (including resource IDs).
fn template() -> Vec<u32> {
    let pair = |a: u16, b: u16| u32::from(a) | (u32::from(b) << 16);
    let mut words = vec![
        WS_POPUP | WS_CAPTION | WS_SYSMENU | (DS_CENTER | DS_MODALFRAME | DS_SETFONT) as u32,
        WS_EX_TOPMOST,
        pair(4, 0),
        pair(0, 310),
        pair(202, 0),
        pair(0, 0), // height, no menu/class/title
    ];
    let mut font = vec![10u16];
    font.extend("Segoe UI".encode_utf16());
    font.push(0);
    words.extend(font.chunks_exact(2).map(|p| pair(p[0], p[1])));
    let mut item = |id: i32, class, x, y, w, h, style| {
        words.extend([
            WS_CHILD | WS_VISIBLE | style,
            0,
            pair(x, y),
            pair(w, h),
            pair(id as u16, 0xffff),
            pair(class, 0),
            0, // atom, empty caption, no creation data + padding
        ]);
    };
    let button = WS_DISABLED | WS_TABSTOP | BS_MULTILINE as u32;
    item(
        BODY,
        0x81,
        10,
        10,
        290,
        120,
        WS_GROUP | WS_VSCROLL | (ES_READONLY | ES_MULTILINE) as u32,
    );
    // Separate group: arrows on No/Allow must never reach the acknowledgement.
    item(
        SURE,
        0x80,
        10,
        134,
        290,
        24,
        button | WS_GROUP | BS_AUTOCHECKBOX as u32,
    );
    item(
        IDCANCEL,
        0x80,
        10,
        164,
        140,
        28,
        button | WS_GROUP | BS_DEFPUSHBUTTON as u32,
    );
    item(YES, 0x80, 160, 164, 140, 28, button);
    words
}

struct Dialog {
    question: Question,
    process: HANDLE,
    shown: Cell<Option<Instant>>,
    state: Cell<State>,
}

impl Drop for Dialog {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.process);
        }
    }
}

// One question per process. A window message never supplies a Rust pointer.
thread_local! {
    static ACTIVE: OnceCell<Dialog> = const { OnceCell::new() };
}

pub(super) fn ask(question: Question) -> Option<&'static str> {
    // Wait on the original process object, even if its PID gets recycled.
    let process = unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, question.server) };
    if process.is_null() {
        return Some("Timeout");
    }
    let dialog = Dialog {
        question,
        process,
        shown: Cell::new(None),
        state: Cell::new(State::Locked),
    };
    ACTIVE.with(|slot| slot.set(dialog)).ok()?;
    let layout = template();
    // The synchronous call owns all window lifetimes. Reentrant messages share
    // only immutable references, with no outstanding borrows across UI calls.
    let result = unsafe {
        DialogBoxIndirectParamW(
            GetModuleHandleW(null_mut()),
            layout.as_ptr().cast(),
            null_mut(),
            Some(proc),
            0,
        )
    };
    let state = ACTIVE.with(|slot| slot.get().map(|d| d.state.get()))?;
    match (result, state) {
        (1, State::Done(answer)) => Some(answer),
        _ => None,
    }
}

unsafe fn setup(hwnd: HWND, q: &Question) -> bool {
    let body = q.text.replace("\r\n", "\n").replace('\n', "\r\n");
    for (id, value) in [
        (0, &q.title),
        (BODY, &body),
        (SURE, &q.sure),
        (IDCANCEL, &q.no),
        (YES, &q.yes),
    ] {
        let target = if id == 0 { hwnd } else { GetDlgItem(hwnd, id) };
        let label = if id == 0 || id == BODY {
            value.clone()
        } else {
            value.replace('&', "&&")
        };
        let wide: Vec<u16> = label.encode_utf16().chain([0]).collect();
        if target.is_null() || SetWindowTextW(target, wide.as_ptr()) == 0 {
            return false;
        }
    }
    true
}

unsafe extern "system" fn proc(hwnd: HWND, msg: u32, w: usize, l: isize) -> isize {
    ACTIVE.with(|slot| match slot.get() {
        Some(d) => dispatch(d, hwnd, msg, w, l),
        None => 0,
    })
}

unsafe fn dispatch(d: &Dialog, hwnd: HWND, msg: u32, w: usize, l: isize) -> isize {
    if msg == WM_INITDIALOG {
        if !setup(hwnd, &d.question) || SetTimer(hwnd, TIMER, 250, None) == 0 {
            EndDialog(hwnd, 0);
        }
        return 1;
    }
    let event = match msg {
        WM_SHOWWINDOW if w != 0 => {
            if d.shown.get().is_none() {
                d.shown.set(Some(Instant::now()));
            }
            return 0;
        }
        WM_TIMER if w == TIMER => {
            // Some ShowWindow modes do not send WM_SHOWWINDOW.
            if d.shown.get().is_none() && IsWindowVisible(hwnd) != 0 {
                d.shown.set(Some(Instant::now()));
            }
            Event::Tick
        }
        WM_CLOSE => Event::Close,
        WM_COMMAND if w >> 16 == BN_CLICKED as usize => {
            let id = (w & 0xffff) as i32;
            if id == IDCANCEL {
                Event::Close
            } else if (id == YES || id == SURE) && l != 0 && l == GetDlgItem(hwnd, id) as isize {
                let checked = IsDlgButtonChecked(hwnd, SURE) == BST_CHECKED;
                if id == YES {
                    Event::Allow(checked)
                } else {
                    Event::Check(checked)
                }
            } else {
                return 0;
            }
        }
        _ => return 0,
    };
    let old = d.state.get();
    let elapsed = d.shown.get().map(|t| t.elapsed()).unwrap_or_default();
    let alive = WaitForSingleObject(d.process, 0) == WAIT_TIMEOUT;
    let new = old.next(&d.question, elapsed, alive, event);
    d.state.set(new);
    if new != old {
        match new {
            State::Done(_) => {
                EndDialog(hwnd, 1);
            }
            State::Ready if old == State::Locked => {
                let no = GetDlgItem(hwnd, IDCANCEL);
                EnableWindow(no, 1);
                SetFocus(no);
                EnableWindow(GetDlgItem(hwnd, SURE), 1);
            }
            _ => {
                EnableWindow(GetDlgItem(hwnd, YES), i32::from(new == State::Checked));
            }
        }
    }
    1
}

#[cfg(test)]
#[test]
fn real_controls_are_locked_and_grouped() {
    use std::time::Duration;
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::IsWindowEnabled;
    let question = Question {
        title: "Permission".into(),
        text: "A&B\n東京".into(),
        sure: "I asked".into(),
        no: "No".into(),
        yes: "Allow".into(),
        server: std::process::id(),
        hold: Duration::from_secs(3),
        limit: Duration::from_secs(75),
    };
    // Modeless and hidden, no external input, no permission issued.
    unsafe {
        let process = OpenProcess(PROCESS_SYNCHRONIZE, 0, question.server);
        assert!(!process.is_null());
        let d = Dialog {
            question,
            process,
            shown: Cell::new(None),
            state: Cell::new(State::Locked),
        };
        assert!(ACTIVE.with(|slot| slot.set(d)).is_ok());
        let layout = template();
        let hwnd = CreateDialogIndirectParamW(
            GetModuleHandleW(null_mut()),
            layout.as_ptr().cast(),
            null_mut(),
            Some(proc),
            0,
        );
        assert!(!hwnd.is_null());
        let enabled = |id| IsWindowEnabled(GetDlgItem(hwnd, id)) != 0;
        assert!(!enabled(SURE) && !enabled(YES) && !enabled(IDCANCEL));
        let mut label = [0u16; 32];
        let n = GetDlgItemTextW(hwnd, BODY, label.as_mut_ptr(), 32);
        assert_eq!(
            String::from_utf16_lossy(&label[..n as usize]),
            "A&B\r\n東京"
        );
        ACTIVE.with(|slot| {
            slot.get()
                .unwrap()
                .shown
                .set(Some(Instant::now() - Duration::from_secs(4)))
        });
        SendMessageW(hwnd, WM_TIMER, TIMER, 0);
        assert!(enabled(SURE) && enabled(IDCANCEL) && !enabled(YES));
        let check = GetDlgItem(hwnd, SURE);
        // BM_CLICK depends on the active desktop. Drive the same check-state
        // change and notification without activating or showing a test window.
        let set = |value: usize| {
            SendMessageW(check, BM_SETCHECK, value, 0);
            SendMessageW(hwnd, WM_COMMAND, SURE as usize, check as isize);
        };
        set(1);
        assert!(enabled(YES));
        assert_eq!(
            GetNextDlgGroupItem(hwnd, GetDlgItem(hwnd, IDCANCEL), 1),
            GetDlgItem(hwnd, YES)
        );
        set(0);
        assert!(!enabled(YES));
        DestroyWindow(hwnd);
    }
}
