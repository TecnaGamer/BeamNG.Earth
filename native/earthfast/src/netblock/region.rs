//! OS lifetime of the server’s download and memory records. A worker can only
//! open an existing object. It never removes the server's name.
use std::io;
#[derive(Clone, Copy)]
pub struct Layout(pub usize);
pub const DOWNLOADS: Layout = Layout(96 * 44);
// Memory readings, one watchdog request, then process retirements.
pub const MEMORY: Layout = Layout((64 + 1 + 16) * 24);
#[cfg(unix)]
const PREFIX: &str = "psm_";
#[cfg(windows)]
const PREFIX: &str = "wnsm_";

pub struct Region {
    pub name: String,
    #[cfg_attr(windows, allow(dead_code))]
    pub object: os::Object,
}

impl Region {
    pub fn create(key: u32, layout: Layout) -> io::Result<Self> {
        let name = format!("{PREFIX}{key:08x}");
        let object = os::open(&name, true, layout.0)?;
        Ok(Self { name, object })
    }

    pub fn attach(name: &str, layout: Layout) -> io::Result<Self> {
        // The name comes from the environment. Never accept a path
        // or a different namespace, even if the OS would permit it.
        let valid = name.strip_prefix(PREFIX).is_some_and(|s| {
            s.len() == 8 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        });
        if !valid {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let object = os::open(name, false, layout.0)?;
        Ok(Self {
            name: name.into(),
            object,
        })
    }
}

#[cfg(unix)]
mod os {

    use std::{ffi::CString, fs::File, io, os::fd::FromRawFd, os::unix::fs::MetadataExt};

    pub struct Object {
        pub file: File,
        pub owner: Option<(u32, CString)>,
    }

    impl Drop for Object {
        fn drop(&mut self) {
            if let Some((pid, name)) = &self.owner {
                // A forked child may have inherited the descriptor.
                if *pid == std::process::id() {
                    // SAFETY: the generated name is a live, terminated string.
                    unsafe {
                        libc::shm_unlink(name.as_ptr());
                    }
                }
            }
        }
    }

    pub(super) fn open(name: &str, create: bool, bytes: usize) -> io::Result<Object> {
        let name = CString::new(format!("/{name}"))?;
        let flags = if create {
            libc::O_CREAT | libc::O_EXCL
        } else {
            0
        };
        // SAFETY: name outlives the call. O_EXCL ensures only the creator
        // may size the file. shm_open sets close-on-exec.
        let fd = unsafe { libc::shm_open(name.as_ptr(), flags | libc::O_RDWR, 0o600) };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        let object = Object {
            // SAFETY: shm_open returned a fresh descriptor, owned here once.
            file: unsafe { File::from_raw_fd(fd) },
            owner: create.then(|| (std::process::id(), name)),
        };
        if create {
            object.file.set_len(bytes as u64)?;
        } else {
            let meta = object.file.metadata()?;
            // SAFETY: geteuid takes no arguments and returns the effective UID.
            let uid = unsafe { libc::geteuid() };
            if !meta.is_file()
                || meta.len() != bytes as u64
                || meta.uid() != uid
                || meta.mode() & 0o077 != 0
            {
                return Err(io::ErrorKind::InvalidData.into());
            }
        }
        Ok(object)
    }
}

#[cfg(windows)]
mod os {

    use std::{
        io,
        os::windows::io::{FromRawHandle, OwnedHandle},
    };
    use windows_sys::Win32::{
        Foundation::{GetLastError, ERROR_ALREADY_EXISTS, INVALID_HANDLE_VALUE},
        System::Memory::{CreateFileMappingW, OpenFileMappingW, FILE_MAP_WRITE, PAGE_READWRITE},
    };
    pub struct Object {
        // Keep the name live until the consumer holds its own mapped view.
        _section: OwnedHandle,
    }
    pub(super) fn open(name: &str, create: bool, bytes: usize) -> io::Result<Object> {
        let key: Vec<u16> = name.encode_utf16().chain(Some(0)).collect();
        // SAFETY: key is terminated. The mapping is page-file backed, with
        // default security and a non-inheritable handle.
        let raw = unsafe {
            if create {
                CreateFileMappingW(
                    INVALID_HANDLE_VALUE,
                    std::ptr::null(),
                    PAGE_READWRITE,
                    0,
                    bytes as u32,
                    key.as_ptr(),
                )
            } else {
                OpenFileMappingW(FILE_MAP_WRITE, 0, key.as_ptr())
            }
        };
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: read this thread's last error immediately after creation.
        let collision = create && unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
        // SAFETY: a successful mapping call returns one owned kernel handle.
        let handle = unsafe { OwnedHandle::from_raw_handle(raw) };
        if collision {
            return Err(io::ErrorKind::AlreadyExists.into());
        }
        Ok(Object { _section: handle })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_other_names() {
        for s in [
            "",
            "psm_1234",
            "psm_abcd/123",
            "wnsm_1234..56",
            "psm_abcdefg1",
            "psm_00000000\0",
        ] {
            assert_eq!(
                Region::attach(s, DOWNLOADS).err().unwrap().kind(),
                io::ErrorKind::InvalidInput
            );
        }
    }

    #[test]
    fn only_owner_removes_name() {
        let key = std::process::id();
        let first = Region::create(key, DOWNLOADS).unwrap();
        let name = first.name.clone();
        let second = Region::attach(&name, DOWNLOADS).unwrap();
        assert_eq!(
            Region::create(key, DOWNLOADS).err().unwrap().kind(),
            io::ErrorKind::AlreadyExists
        );
        drop(second);
        drop(Region::attach(&name, DOWNLOADS).unwrap());
        drop(first);
        assert!(Region::attach(&name, DOWNLOADS).is_err());
        drop(Region::create(key, DOWNLOADS).unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn never_resize_malformed_record_file() {
        let owner = Region::create(std::process::id() ^ (1 << 31), MEMORY).unwrap();
        assert!(Region::attach(&owner.name, DOWNLOADS).is_err());
        owner.object.file.set_len(1).unwrap();
        assert!(Region::attach(&owner.name, MEMORY).is_err());
        assert_eq!(owner.object.file.metadata().unwrap().len(), 1);
    }
}
