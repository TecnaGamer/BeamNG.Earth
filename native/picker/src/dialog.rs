use super::Request;
use windows::{
    core::{w, Result, HRESULT, HSTRING, PCWSTR},
    Win32::{
        Foundation::{ERROR_CANCELLED, HWND},
        System::Com::{
            CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_INPROC_SERVER,
            COINIT_APARTMENTTHREADED,
        },
        UI::{
            Shell::{
                Common::COMDLG_FILTERSPEC, FileOpenDialog, IFileOpenDialog, IShellItem,
                SHCreateItemFromParsingName, FOS_FILEMUSTEXIST, FOS_FORCEFILESYSTEM,
                FOS_PATHMUSTEXIST, FOS_PICKFOLDERS, SIGDN_FILESYSPATH,
            },
            WindowsAndMessaging::{
                CreateWindowExW, DestroyWindow, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
            },
        },
    },
};

pub(super) fn show(
    req: &Request,
    filters: &[(&str, &str)],
) -> std::result::Result<Option<String>, ()> {
    // SAFETY: this process's only UI thread owns the apartment. All interfaces
    // and the hidden owner are released on that thread before CoUninitialize.
    unsafe {
        CoInitializeEx(None, COINIT_APARTMENTTHREADED)
            .ok()
            .map_err(|_| ())?;
        let result = with_owner(req, filters);
        CoUninitialize();
        result.map_err(|_| ())
    }
}

unsafe fn with_owner(req: &Request, filters: &[(&str, &str)]) -> Result<Option<String>> {
    let owner = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        w!("STATIC"),
        w!(""),
        WS_POPUP,
        0,
        0,
        0,
        0,
        None,
        None,
        None,
        None,
    )?;
    let result = choose(owner, req, filters);
    let _ = DestroyWindow(owner);
    result
}

unsafe fn choose(owner: HWND, req: &Request, filters: &[(&str, &str)]) -> Result<Option<String>> {
    let dialog: IFileOpenDialog = CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER)?;
    let kind = if req.folder {
        FOS_PICKFOLDERS
    } else {
        FOS_FILEMUSTEXIST
    };
    dialog.SetOptions(dialog.GetOptions()? | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | kind)?;
    if !req.title.is_empty() {
        dialog.SetTitle(&HSTRING::from(&req.title))?;
    }
    // Keep UTF-16 storage alive through Show. No path or title is shell code.
    let strings: Vec<_> = filters
        .iter()
        .map(|&(label, spec)| (HSTRING::from(label), HSTRING::from(spec)))
        .collect();
    let specs: Vec<_> = strings
        .iter()
        .map(|(label, spec)| COMDLG_FILTERSPEC {
            pszName: PCWSTR(label.as_ptr()),
            pszSpec: PCWSTR(spec.as_ptr()),
        })
        .collect();
    if !req.folder {
        dialog.SetFileTypes(&specs)?;
    }
    if !req.start.is_empty() && std::path::Path::new(&req.start).is_dir() {
        let item: Result<IShellItem> =
            SHCreateItemFromParsingName(&HSTRING::from(&req.start), None);
        if let Ok(item) = item {
            // A disconnected drive should not prevent picking somewhere else.
            let _ = dialog.SetFolder(&item);
        }
    }
    if let Err(e) = dialog.Show(owner) {
        if e.code() == HRESULT::from_win32(ERROR_CANCELLED.0) {
            return Ok(None);
        }
        return Err(e);
    }
    let path = dialog.GetResult()?.GetDisplayName(SIGDN_FILESYSPATH)?;
    // GetDisplayName returns a NUL-terminated, task-allocated string.
    let text = path.to_string();
    CoTaskMemFree(Some(path.as_ptr().cast()));
    Ok(Some(text?))
}
