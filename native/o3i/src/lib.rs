//! Buildings and ground of open3dEarth's instruction files for server/o3i.py and server/o3iground.py, over the
//! project's own readers (vendor/). A plain C interface, so that the same five functions work from a library of their own (tools/build_o3i.py) and from
//! earthfast. A request is JSON, an answer is made of plain arrays (reply.rs); no file is written.
//!
//! Results: 0 done; 1 refused, and the same files always will be; 2 not readable now; 3 not a proper call; 4 a panic,
//! caught here. After any but 0 the answer is the reason in words, without paths.
mod budget;
mod ground;
mod material;
mod ops;
mod reply;

use o3e_reader_host::{store::Site, Error};
use std::{
    collections::BTreeMap,
    mem::ManuallyDrop,
    panic::{catch_unwind, AssertUnwindSafe},
    ptr, slice,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
};

/// Raise with every change of this interface (server/o3i.py ABI).
const ABI: u32 = 3;

enum Fail {
    Refused(String),
    Unread(String),
    Bad(&'static str),
}

impl From<Error> for Fail {
    fn from(e: Error) -> Self {
        let (_, class, detail) = e.describe();
        match e {
            Error::Usage => Fail::Bad("area"),
            e if e.transient() => Fail::Unread(format!("{class}: {detail}")),
            _ => Fail::Refused(format!("{class}: {detail}")),
        }
    }
}

/// An answer's bytes. Given back with o3i_free.
#[repr(C)]
pub struct O3iBuf {
    ptr: *mut u8,
    len: usize,
    cap: usize,
}

/// What a handle stands for.
enum Opened {
    Site(Box<Site>),
    Ground(Box<ground::Ground>),
}

/// The open sites and grounds by handle: numbers, so that a wrong one is found out, each used once.
struct Sites {
    last: u64,
    open: BTreeMap<u64, Arc<Opened>>,
}
static SITES: Mutex<Sites> = Mutex::new(Sites { last: 0, open: BTreeMap::new() });

fn sites() -> MutexGuard<'static, Sites> {
    // (a panic while it was held left the map whole)
    SITES.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Runs f and writes its answer or its reason to out.
///
/// # Safety
/// out is null or writable.
unsafe fn answer(out: *mut O3iBuf, f: impl FnOnce() -> Result<Vec<u8>, Fail>) -> i32 {
    if out.is_null() {
        return 3;
    }
    let (code, bytes) = match catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(bytes)) => (0, bytes),
        Ok(Err(Fail::Refused(why))) => (1, why.into_bytes()),
        Ok(Err(Fail::Unread(why))) => (2, why.into_bytes()),
        Ok(Err(Fail::Bad(why))) => (3, why.into()),
        Err(_) => (4, b"panic".to_vec()),
    };
    let mut bytes = ManuallyDrop::new(bytes);
    out.write(O3iBuf { ptr: bytes.as_mut_ptr(), len: bytes.len(), cap: bytes.capacity() });
    code
}

/// # Safety
/// req points to n readable bytes, or is null.
unsafe fn request<'a>(req: *const u8, n: usize) -> Result<&'a [u8], Fail> {
    if n == 0 {
        Ok(&[])
    } else if req.is_null() || n > isize::MAX as usize {
        Err(Fail::Bad("request"))
    } else {
        Ok(slice::from_raw_parts(req, n))
    }
}

#[no_mangle]
pub extern "C" fn o3i_abi() -> u32 {
    ABI
}

/// Opens a site's buildings: {"dir", "area" (null: its only one), "pin" (null: its latest build)}, or one area of its
/// ground: the same with "ground": true, the area named. The answer is empty.
///
/// # Safety
/// req points to n readable bytes. handle and out are null (refused) or writable.
#[no_mangle]
pub unsafe extern "C" fn o3i_open(req: *const u8, n: usize, handle: *mut u64, out: *mut O3iBuf) -> i32 {
    answer(out, || {
        if handle.is_null() {
            return Err(Fail::Bad("handle"));
        }
        handle.write(0);
        let site = Arc::new(ops::open(request(req, n)?)?);
        let mut sites = sites();
        sites.last += 1;
        let number = sites.last;
        sites.open.insert(number, site);
        handle.write(number);
        Ok(Vec::new())
    })
}

/// One operation: on a site (ops.rs) 1 info, 2 near, 3 list, 4 mesh; on a ground (ground.rs) 1 info, 5 heights. Threads may call at the same time.
///
/// # Safety
/// req points to n readable bytes. out is null (refused) or writable.
#[no_mangle]
pub unsafe extern "C" fn o3i_call(handle: u64, op: u32, req: *const u8, n: usize, out: *mut O3iBuf) -> i32 {
    answer(out, || {
        let site = sites().open.get(&handle).cloned();
        ops::call(&*site.ok_or(Fail::Bad("handle"))?, op, request(req, n)?)
    })
}

/// Gives an answer back and empties out.
///
/// # Safety
/// out is null or an answer of o3i_open or o3i_call, unchanged since, or emptied already.
#[no_mangle]
pub unsafe extern "C" fn o3i_free(out: *mut O3iBuf) {
    if let Some(buf) = out.as_mut() {
        if !buf.ptr.is_null() {
            drop(Vec::from_raw_parts(buf.ptr, buf.len, buf.cap));
        }
        *buf = O3iBuf { ptr: ptr::null_mut(), len: 0, cap: 0 };
    }
}

/// Closes a site. A call still running on it ends as it would have.
#[no_mangle]
pub extern "C" fn o3i_close(handle: u64) {
    let site = sites().open.remove(&handle);
    drop(site); // (after the lock was given back)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn said(code: i32, f: impl FnOnce() -> Result<Vec<u8>, Fail>) -> String {
        let mut out = O3iBuf { ptr: ptr::null_mut(), len: 0, cap: 0 };
        unsafe {
            assert_eq!(answer(&mut out, f), code);
            let got = String::from_utf8(slice::from_raw_parts(out.ptr, out.len).to_vec()).unwrap();
            o3i_free(&mut out);
            assert!(out.ptr.is_null());
            o3i_free(&mut out);
            got
        }
    }

    #[test]
    fn every_end_has_its_code() {
        assert_eq!(said(0, || Ok(b"yes".to_vec())), "yes");
        assert_eq!(said(0, || Ok(Vec::new())), "");
        assert_eq!(said(1, || Err(Error::Integrity("brotli").into())), "INTEGRITY: brotli");
        assert_eq!(said(2, || Err(Error::Io(std::io::ErrorKind::NotFound).into())), "TRANSIENT: NotFound");
        assert_eq!(said(2, || Err(Error::Integrity("stored").into())), "INTEGRITY: stored");
        assert_eq!(said(3, || Err(Error::Usage.into())), "area");
        assert_eq!(said(4, || panic!("a bug")), "panic");
    }

    #[test]
    fn a_panic_with_the_lock_leaves_the_table_usable() {
        said(4, || {
            let _held = sites();
            panic!("a bug")
        });
        assert!(sites().open.is_empty());
    }
}
