//! Check whether the game may own the profile settings. Only a completed
//! negative query permits clearing the game's post-update setting.

#[cfg(any(windows, target_os = "linux"))]
const WINDOWS_GAME: &str = "BeamNG.drive.x64.exe";

#[cfg(target_os = "linux")]
pub(super) fn running() -> Option<bool> {
    linux::scan(std::path::Path::new("/proc"))
}

#[cfg(target_os = "linux")]
mod linux {
    use super::WINDOWS_GAME;
    use earth_launcher::game_lifecycle::game_command;
    use std::{
        fs,
        io::{self, Read},
        os::unix::fs::MetadataExt,
        path::Path,
    };

    fn unrelated(error: &io::Error, pid: &Path, uid: u32) -> bool {
        // Processes can exit during enumeration. Other accounts' process
        // links are normally protected by the kernel.
        error.kind() == io::ErrorKind::NotFound
            || (error.kind() == io::ErrorKind::PermissionDenied
                && fs::metadata(pid).is_ok_and(|m| m.uid() != uid))
    }

    pub(super) fn scan(root: &Path) -> Option<bool> {
        let uid = fs::metadata(root.join("self")).ok()?.uid();
        let mut result = Some(false);
        let mut cmd = Vec::with_capacity(4096);
        for entry in fs::read_dir(root).ok()? {
            let Ok(entry) = entry else {
                result = None;
                continue;
            };
            if !entry
                .file_name()
                .as_encoded_bytes()
                .iter()
                .all(u8::is_ascii_digit)
            {
                continue;
            }
            let pid = entry.path();
            cmd.clear();
            let found = fs::File::open(pid.join("cmdline"))
                .and_then(|mut file| file.read_to_end(&mut cmd))
                .and_then(|_| {
                    game_command(&cmd, ["BeamNG.drive.x64", WINDOWS_GAME], || {
                        fs::read_link(pid.join("exe")).map(|p| p.to_string_lossy().into_owned())
                    })
                });
            match found {
                Ok(true) => return Some(true),
                Err(e) if !unrelated(&e, &pid, uid) => result = None,
                _ => {}
            }
        }
        result
    }

    #[test]
    fn handles_steam_proton_cef_and_incomplete_queries() {
        use std::os::unix::fs::symlink;
        let root = std::env::temp_dir().join(format!("earth-proc-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        assert_eq!(scan(&root), None);
        symlink(".", root.join("self")).unwrap();
        for name in ["1", "2", "3", "ignore"] {
            fs::create_dir(root.join(name)).unwrap();
        }
        // A vanished process and a non-numeric directory are irrelevant.
        fs::write(root.join("ignore/cmdline"), b"BeamNG.drive.x64").unwrap();
        fs::write(
            root.join("2/cmdline"),
            b"/game/BeamNG.drive.x64\0--type=renderer\0",
        )
        .unwrap();
        fs::write(root.join("3/cmdline"), b"/bin/loader\0").unwrap();
        symlink("/bin/loader", root.join("3/exe")).unwrap();
        assert_eq!(scan(&root), Some(false));
        fs::remove_file(root.join("3/exe")).unwrap();
        symlink("/steam/runtime/BeamNG.drive.x64", root.join("3/exe")).unwrap();
        assert_eq!(scan(&root), Some(true));
        fs::write(root.join("3/cmdline"), b"/bin/loader --type=gpu-process\0").unwrap();
        assert_eq!(scan(&root), Some(false));
        fs::create_dir(root.join("1/cmdline")).unwrap();
        assert_eq!(scan(&root), None);
        for name in ["/bin/BeamNG.drive.x64", r"C:\Bin64\BeamNG.drive.x64.exe"] {
            fs::write(root.join("2/cmdline"), name).unwrap();
            assert_eq!(scan(&root), Some(true));
        }
        fs::remove_dir_all(root).unwrap();
    }
}

#[cfg(windows)]
pub(super) fn running() -> Option<bool> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle, RawHandle};

    const TH32CS_SNAPPROCESS: u32 = 2;
    const ERROR_NO_MORE_FILES: i32 = 18;
    // PROCESSENTRY32W from tlhelp32.h. th32DefaultHeapID is pointer-sized.
    #[repr(C)]
    struct Entry {
        size: u32,
        usage: u32,
        pid: u32,
        heap: usize,
        module: u32,
        threads: u32,
        parent: u32,
        priority: i32,
        flags: u32,
        name: [u16; 260],
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> RawHandle;
        fn Process32FirstW(snapshot: RawHandle, entry: *mut Entry) -> i32;
        fn Process32NextW(snapshot: RawHandle, entry: *mut Entry) -> i32;
    }

    // SAFETY: Transfer a valid snapshot handle exactly once. Entry is plain
    // integer storage and remains writable while either Win32 call runs.
    unsafe {
        let raw = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if raw as isize == -1 || raw.is_null() {
            return None;
        }
        let snapshot = OwnedHandle::from_raw_handle(raw);
        let mut entry: Entry = std::mem::zeroed();
        entry.size = std::mem::size_of::<Entry>() as u32;
        if Process32FirstW(snapshot.as_raw_handle(), &mut entry) == 0 {
            return None;
        }
        loop {
            // A same-name helper also protects the profile. Toolhelp does
            // not provide command lines to distinguish those processes.
            if entry.name[WINDOWS_GAME.len()] == 0
                && WINDOWS_GAME
                    .bytes()
                    .zip(&entry.name)
                    .all(|(b, &w)| u8::try_from(w).is_ok_and(|c| b.eq_ignore_ascii_case(&c)))
            {
                return Some(true);
            }
            if Process32NextW(snapshot.as_raw_handle(), &mut entry) == 0 {
                return (std::io::Error::last_os_error().raw_os_error()
                    == Some(ERROR_NO_MORE_FILES))
                .then_some(false);
            }
        }
    }
}

#[cfg(not(any(windows, target_os = "linux")))]
pub(super) fn running() -> Option<bool> {
    None
}
