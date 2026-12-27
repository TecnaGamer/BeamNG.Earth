//! Single caller per worker. Host memory must remain valid for each call.
//! Error record is LE code u16, tag[4], zero u16, offset u32 (12 bytes).
use crate::{
    container,
    error::{Code, Error, Result},
    fmath,
};
use std::{
    alloc::{alloc_zeroed, dealloc, Layout},
    cell::Cell,
    ptr, slice,
};

thread_local! {static LAST:Cell<Option<Error>>=const{Cell::new(None)};}
fn guard<T>(failure: T, f: impl FnOnce() -> Result<T> + std::panic::UnwindSafe) -> T {
    match std::panic::catch_unwind(f).unwrap_or_else(|_| Err(Code::Panic.at(0))) {
        Ok(value) => value,
        Err(e) => {
            LAST.set(Some(e));
            failure
        }
    }
}
#[no_mangle]
pub extern "C" fn o3e_abi_version() -> u32 {
    4
}

fn layout(len: u32) -> Result<Layout> {
    if len == 0 || len as usize > container::MAX_OBJECT {
        return Err(Code::Allocation.at(0));
    }
    Layout::from_size_align(len as usize, 8).map_err(|_| Code::Allocation.at(0))
}
#[no_mangle]
pub extern "C" fn o3e_alloc(len: u32) -> *mut u8 {
    guard(ptr::null_mut(), || {
        // SAFETY: layout refuses zero and excessive lengths.
        LIVE.with_borrow_mut(|a| a.try_reserve(1))
            .map_err(|_| Code::Allocation.at(0))?;
        let p = unsafe { alloc_zeroed(layout(len)?) };
        if p.is_null() {
            Err(Code::Allocation.at(0))
        } else {
            LIVE.with_borrow_mut(|a| a.push((p as usize, len)));
            Ok(p)
        }
    })
}
/// # Safety
/// Pass null or a live o3e_alloc pointer and its original length exactly once.
#[no_mangle]
pub unsafe extern "C" fn o3e_free(p: *mut u8, len: u32) {
    guard((), || {
        if !p.is_null() {
            LIVE.with_borrow_mut(|a| {
                let i = a
                    .iter()
                    .position(|x| *x == (p as usize, len))
                    .ok_or(Code::Argument.at(0))?;
                a.swap_remove(i);
                Ok(())
            })?;
            unsafe { dealloc(p, layout(len)?) }
        }
        Ok(())
    })
}
/// # Safety
/// out is null or writable for 12 bytes.
#[no_mangle]
pub unsafe extern "C" fn o3e_last_error(out: *mut u8) -> i32 {
    let Some(e) = LAST.get() else { return 0 };
    if !out.is_null() {
        let mut rec = [0u8; 12];
        rec[..2].copy_from_slice(&(e.code as u16).to_le_bytes());
        rec[2..6].copy_from_slice(&e.chunk);
        rec[8..].copy_from_slice(&e.offset.to_le_bytes());
        unsafe { ptr::write(out.cast::<[u8; 12]>(), rec) };
    }
    e.code as i32
}
/// # Safety
/// Inputs are readable for len and 32 bytes respectively. out is a disjoint
/// writable 68-byte fingerprint buffer. All pointers are borrowed for this call.
#[no_mangle]
pub unsafe extern "C" fn o3e_container_check(
    p: *const u8,
    len: u32,
    root: *const u8,
    out: *mut u8,
) -> i32 {
    let ok = guard(false, || {
        if len as usize > container::MAX_OBJECT {
            return Err(Code::Length.at(24));
        }
        if p.is_null() || root.is_null() || out.is_null() {
            return Err(Code::Argument.at(0));
        }
        let bytes = unsafe { slice::from_raw_parts(p, len as usize) };
        let expected = unsafe { &*root.cast::<[u8; 32]>() };
        let record = container::fingerprint(bytes, expected)?;
        unsafe { ptr::write(out.cast::<[u8; 68]>(), record) };
        Ok(true)
    });
    if ok {
        0
    } else {
        unsafe { o3e_last_error(ptr::null_mut()) }
    }
}
/// # Safety
/// out must be writable for 32 bytes.
#[no_mangle]
pub unsafe extern "C" fn o3e_smoke(out: *mut u8) -> i32 {
    let ok = guard(false, || {
        if out.is_null() {
            return Err(Code::Argument.at(0));
        }
        unsafe { ptr::write(out.cast::<[u8; 32]>(), fmath::smoke()) };
        Ok(true)
    });
    if ok {
        0
    } else {
        unsafe { o3e_last_error(ptr::null_mut()) }
    }
}
#[no_mangle]
pub extern "C" fn o3e_sin(x: f64) -> f64 {
    fmath::sin(x)
}
#[no_mangle]
pub extern "C" fn o3e_cos(x: f64) -> f64 {
    fmath::cos(x)
}
#[no_mangle]
pub extern "C" fn o3e_atan2(y: f64, x: f64) -> f64 {
    fmath::atan2(y, x)
}
#[no_mangle]
pub extern "C" fn o3e_hypot(x: f64, y: f64) -> f64 {
    fmath::hypot(x, y)
}

#[cfg(all(test, not(target_arch = "wasm32")))]
#[test]
fn native_panic_is_contained() {
    assert!(!guard(false, || panic!("injected")));
    assert_eq!(unsafe { o3e_last_error(ptr::null_mut()) }, 900);
    assert!(guard(false, || Ok(true)));
}

/// Diagnostic only. Negative error code or byte length. Null output benchmarks decode + pack.
/// # Safety
/// Input is readable for len bytes, non-null output is disjoint and writable for cap bytes.
#[cfg(feature = "harness")]
#[no_mangle]
pub unsafe extern "C" fn o3e_geo_dump(p: *const u8, len: u32, out: *mut u8, cap: u32) -> i32 {
    guard(None, || {
        if p.is_null() || len as usize > container::MAX_OBJECT {
            return Err(Code::Argument.at(0));
        }
        let input = unsafe { slice::from_raw_parts(p, len as usize) };
        let bytes = crate::geo_harness::run(input, !out.is_null())?;
        if !out.is_null() {
            if bytes.len() > cap as usize {
                return Err(Code::Allocation.at(0));
            }
            unsafe { ptr::copy_nonoverlapping(bytes.as_ptr(), out, bytes.len()) };
        }
        Ok(Some(bytes.len() as i32))
    })
    .unwrap_or_else(|| unsafe { o3e_last_error(ptr::null_mut()) }.saturating_neg())
}

use crate::tile::{Info, Tile};
use std::cell::RefCell;
use Code::{Allocation, Argument};
enum State {
    Open(Tile),
    Sealed(Vec<u8>, Vec<u8>),
    Failed,
}
struct Slot {
    generation: u32,
    state: Option<State>,
}
thread_local! {
 static LIVE:RefCell<Vec<(usize,u32)>>=const{RefCell::new(Vec::new())};
 static SLOTS:RefCell<[Slot;8]>=const{RefCell::new([const{Slot{generation:0,state:None}};8])};
}
fn with_handle<T>(h: u32, f: impl FnOnce(&mut State) -> Result<T>) -> Result<T> {
    SLOTS.with_borrow_mut(|slots| {
        let slot = slots.get_mut((h & 7) as usize).ok_or(Argument.at(0))?;
        if slot.generation != h >> 3 {
            return Err(Argument.at(0));
        }
        f(slot.state.as_mut().ok_or(Argument.at(0))?)
    })
}
fn status(f: impl FnOnce() -> Result<()> + std::panic::UnwindSafe) -> i32 {
    if guard(false, || {
        f()?;
        Ok(true)
    }) {
        0
    } else {
        unsafe { o3e_last_error(ptr::null_mut()) }
    }
}
thread_local! {
    static TABLES: RefCell<crate::tables::Tables> = RefCell::default();
}

/// # Safety
/// Borrow readable table bytes and the 32-byte SHA-256 from the index.
#[no_mangle]
pub unsafe extern "C" fn o3e_tables_load(p: *const u8, len: u32, pin: *const u8) -> i32 {
    status(|| {
        TABLES.with_borrow_mut(|tables| {
            *tables = Default::default();
            if p.is_null() || pin.is_null() || len as usize > container::MAX_OBJECT {
                return Err(Argument.at(0));
            }
            let bytes = unsafe { slice::from_raw_parts(p, len as usize) };
            let expected = unsafe { &*pin.cast::<[u8; 32]>() };
            tables.load(bytes, expected).map(|_| ())
        })
    })
}

/// # Safety
/// Borrow readable object, root[32] and opts[40], and a disjoint writable Info.
/// All calls and allocations for one worker stay on the same thread.
#[no_mangle]
pub unsafe extern "C" fn o3e_tile_begin(
    obj: *const u8,
    len: u32,
    root: *const u8,
    opts: *const u8,
    info: *mut Info,
) -> u32 {
    unsafe { begin(obj, len, root, opts, info, false, None) }
}

/// ABI 4 with expected grid coordinates. Level is still opts[3].
/// # Safety
/// Identical memory and threading requirements to o3e_tile_begin.
#[no_mangle]
pub unsafe extern "C" fn o3e_tile_begin_at(
    obj: *const u8,
    len: u32,
    root: *const u8,
    opts: *const u8,
    info: *mut Info,
    x: i32,
    y: i32,
) -> u32 {
    unsafe { begin(obj, len, root, opts, info, false, Some((x, y))) }
}

#[cfg(any(feature = "harness", feature = "r25-harness"))]
/// # Safety
/// Borrow readable object, root[32] and opts[32], and a disjoint writable Info.
/// All calls and allocations for one worker stay on the same thread.
#[no_mangle]
pub unsafe extern "C" fn o3e_test_begin(
    obj: *const u8,
    len: u32,
    root: *const u8,
    opts: *const u8,
    info: *mut Info,
) -> u32 {
    unsafe { begin(obj, len, root, opts, info, true, None) }
}

unsafe fn begin(
    obj: *const u8,
    len: u32,
    root: *const u8,
    opts: *const u8,
    info: *mut Info,
    hybrid: bool,
    xy: Option<(i32, i32)>,
) -> u32 {
    guard(0, || {
        if len as usize > container::MAX_OBJECT {
            return Err(Code::Length.at(24));
        }
        if obj.is_null() || root.is_null() || opts.is_null() || info.is_null() {
            return Err(Argument.at(0));
        }
        // Check the prefix before borrowing the extended ABI 4 options.
        let version = u16::from_le_bytes(unsafe { *opts.cast::<[u8; 2]>() });
        if version != if hybrid { 3 } else { 4 } {
            return Err(Argument.at(0));
        }
        let mut r = crate::bytes::Reader::new(unsafe {
            slice::from_raw_parts(opts, if hybrid { 32 } else { 40 })
        });
        r.u16()?;
        let layout = r.u8()?;
        let level = r.u8()?;
        let flags = r.u16()?;
        let groups = r.u16()?;
        let limit = r.u32()?;
        if flags & !(if hybrid { 2 } else { 15 }) != 0
            || r.u32()? != 0
            || (flags & 12 != 0 && (layout != 0 || flags & 3 != 1))
        {
            return Err(Argument.at(4));
        }
        let origin = if flags & 1 != 0 {
            Some([
                f64::from_bits(r.u64()?),
                f64::from_bits(r.u64()?),
                f64::from_bits(r.u64()?),
            ])
        } else {
            if r.take(r.remaining())?.iter().any(|&x| x != 0) {
                return Err(Argument.at(16));
            }
            None
        };
        SLOTS.with_borrow_mut(|slots| {
            let (i, s) = slots
                .iter_mut()
                .enumerate()
                .find(|(_, s)| s.state.is_none() && s.generation < u32::MAX >> 3)
                .ok_or(Allocation.at(0))?;
            let bytes = unsafe { slice::from_raw_parts(obj, len as usize) };
            let pin = unsafe { &*root.cast::<[u8; 32]>() };
            let options = crate::tile::Options {
                layout,
                level,
                limit,
                max_groups: groups,
                origin,
                no_fac: flags & 2 != 0,
            };
            let (t, meta) = TABLES.with_borrow(|tables| {
                Tile::decode(bytes, pin, options, tables.get(), hybrid, flags & 12, xy)
            })?;
            s.generation = s.generation.checked_add(1).ok_or(Allocation.at(0))?;
            s.state = Some(State::Open(t));
            unsafe { ptr::write_unaligned(info, meta) };
            Ok((s.generation << 3) | i as u32)
        })
    })
}
#[cfg(any(feature = "harness", feature = "r25-harness"))]
mod external {
    use super::*;
    use crate::tile::Facade;
    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct PackedDesc {
        pub name: *const u8,
        pub name_len: u32,
        pub lo: [f64; 3],
        pub step: f64,
        pub fmt: u8,
        pub width: u8,
        pub pad: u16,
        pub nv: u32,
        pub ni: u32,
        pub pos: *const u8,
        pub nrm: *const u8,
        pub uv: *const u8,
        pub idx: *const u8,
    }
    trait Inputs {
        // All arrays must be independent live allocations with exact extents. The
        // descriptor has no byte lengths, so a linear-memory range check is insufficient.
        fn input(&self, p: *const u8, n: usize) -> Result<&[u8]> {
            if n == 0 && p.is_null() {
                return Ok(&[]);
            }
            if !LIVE.with_borrow(|a| {
                a.iter()
                    .any(|&(q, len)| q == p as usize && len as usize == n)
            }) {
                return Err(Argument.at(0));
            }
            // SAFETY: allocation is live, thread-local, and cannot be freed during add.
            Ok(unsafe { slice::from_raw_parts(p, n) })
        }
    }
    impl Inputs for PackedDesc {}
    impl PackedDesc {
        fn read(&self) -> Result<Facade<'_>> {
            let (v, i) = (self.nv as usize, self.ni as usize);
            if v > 1 << 20 || i > 3 << 20 {
                return Err(Code::Budget.at(0));
            }
            if !matches!(self.fmt, 3 | 7)
                || self.pad != 0
                || self.width != if v > 65535 { 4 } else { 2 }
                || v == 0
                || i == 0
            {
                return Err(Argument.at(0));
            }
            let half = self.fmt == 7;
            use crate::streams::product;
            Ok(Facade {
                name: self.input(self.name, self.name_len as usize)?,
                lo: self.lo,
                step: self.step,
                half,
                pos: self.input(self.pos, product(v, 8)?)?,
                nrm: self.input(self.nrm, product(v, 4)?)?,
                uv: self.input(self.uv, product(v, if half { 4 } else { 8 })?)?,
                idx: self.input(self.idx, product(i, self.width as usize)?)?,
            })
        }
    }
    /// # Safety
    /// d points to a readable PackedDesc or is null. Its arrays use o3e_alloc.
    #[no_mangle]
    pub unsafe extern "C" fn o3e_tile_add_packed(handle: u32, d: *const PackedDesc) -> i32 {
        add(handle, |t| {
            t.require_packed()?;
            if d.is_null() {
                return Err(Argument.at(0));
            }
            let desc = unsafe { d.read_unaligned() };
            t.add(desc.read()?)
        })
    }

    /// ABI 3. Counts are vertices and individual indices. Runs reserved for 4e.
    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct RawDesc {
        pub name: *const u8,
        pub name_len: u32,
        pub nv: u32,
        pub ni: u32,
        pub pos: *const u8,
        pub nrm: *const u8,
        pub uv: *const u8,
        pub idx: *const u8,
        pub run_lengths: *const u8,
        pub n_runs: u32,
    }
    impl Inputs for RawDesc {}
    impl RawDesc {
        fn read(&self) -> Result<crate::pack::Raw<'_>> {
            let (v, i) = (self.nv as usize, self.ni as usize);
            if v == 0
                || v > 1 << 20
                || i == 0
                || i > 3 << 20
                || i % 3 != 0
                || self.name_len > 255
                || !self.run_lengths.is_null()
                || self.n_runs != 0
            {
                return Err(Code::RawInput.at(0));
            }
            // SAFETY: input verifies exact live, 8-aligned o3e_alloc extents.
            // All bit patterns are valid for f32 and u32. No borrow escapes add.
            use crate::streams::product;
            let p = self.input(self.pos, product(v, 12)?)?;
            let n = self.input(self.nrm, product(v, 12)?)?;
            let u = self.input(self.uv, product(v, 8)?)?;
            let t = self.input(self.idx, product(i, 4)?)?;
            Ok(crate::pack::Raw {
                name: self.input(self.name, self.name_len as usize)?,
                pos: unsafe { slice::from_raw_parts(p.as_ptr().cast(), v) },
                nrm: unsafe { slice::from_raw_parts(n.as_ptr().cast(), v) },
                uv: unsafe { slice::from_raw_parts(u.as_ptr().cast(), v) },
                idx: unsafe { slice::from_raw_parts(t.as_ptr().cast(), i / 3) },
            })
        }
    }
    /// # Safety
    /// d is readable for one RawDesc. On wasm it must be its own live o3e_alloc.
    /// Input arrays are separate exact o3e_alloc buffers, immutable for this call.
    #[no_mangle]
    pub unsafe extern "C" fn o3e_tile_add_raw(handle: u32, d: *const RawDesc) -> i32 {
        add(handle, |t| {
            if d.is_null() {
                return Err(Argument.at(0));
            }
            #[cfg(target_arch = "wasm32")]
            if !LIVE
                .with_borrow(|a| a.contains(&(d as usize, std::mem::size_of::<RawDesc>() as u32)))
            {
                return Err(Argument.at(0));
            }
            t.add_raw(unsafe { d.read_unaligned() }.read()?)
        })
    }

    fn add(handle: u32, f: impl FnOnce(&mut Tile) -> Result<()> + std::panic::UnwindSafe) -> i32 {
        status(|| {
            with_handle(handle, |s| {
                if !matches!(s, State::Open(_)) {
                    return Err(Argument.at(0));
                }
                let State::Open(mut t) = std::mem::replace(s, State::Failed) else {
                    return Err(Argument.at(0));
                };
                f(&mut t)?;
                *s = State::Open(t);
                Ok(())
            })
        })
    }
}
/// Optional raw arrays for the unquantised worker only (opts bit 2).
/// Borrowed from the sealed transaction until tile_free.
/// # Safety
/// len must point to a writable u32.
#[no_mangle]
pub unsafe extern "C" fn o3e_tile_raw(handle: u32, len: *mut u32) -> *const u8 {
    guard(ptr::null(), || {
        with_handle(handle, |s| {
            let State::Sealed(_, raw) = s else {
                return Err(Argument.at(0));
            };
            if raw.is_empty() || len.is_null() {
                return Err(Argument.at(0));
            }
            unsafe {
                ptr::write_unaligned(len, u32::try_from(raw.len()).map_err(|_| Allocation.at(0))?);
            }
            Ok(raw.as_ptr())
        })
    })
}

#[no_mangle]
pub extern "C" fn o3e_tile_finish(handle: u32) -> i32 {
    status(|| {
        with_handle(handle, |s| {
            if !matches!(s, State::Open(_)) {
                return Err(Argument.at(0));
            }
            let State::Open(mut t) = std::mem::replace(s, State::Failed) else {
                return Err(Argument.at(0));
            };
            let raw = std::mem::take(&mut t.raw);
            *s = State::Sealed(t.finish()?, raw);
            Ok(())
        })
    })
}
#[no_mangle]
pub extern "C" fn o3e_tile_blob(handle: u32) -> *const u8 {
    guard(ptr::null(), || {
        with_handle(handle, |s| match s {
            State::Sealed(b, _) => Ok(b.as_ptr()),
            _ => Err(Argument.at(0)),
        })
    })
}
#[no_mangle]
pub extern "C" fn o3e_tile_blob_len(handle: u32) -> u32 {
    guard(0, || {
        with_handle(handle, |s| match s {
            State::Sealed(b, _) => Ok(b.len() as u32),
            _ => Err(Argument.at(0)),
        })
    })
}
#[no_mangle]
pub extern "C" fn o3e_tile_free(handle: u32) {
    guard((), || {
        SLOTS.with_borrow_mut(|slots| {
            let s = slots.get_mut((handle & 7) as usize).ok_or(Argument.at(0))?;
            if s.generation != handle >> 3 || s.state.take().is_none() {
                return Err(Argument.at(0));
            }
            Ok(())
        })
    })
}
#[cfg(all(feature = "harness", target_arch = "wasm32"))]
#[no_mangle]
pub extern "C" fn o3e_test_trap() {
    panic!("injected")
}

#[cfg(feature = "r25-harness")]
mod decode_test {
    use super::*;
    use std::alloc::{GlobalAlloc, System};
    use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};

    // Diagnostic builds only. Count live bytes, not wasm's monotone page count.
    struct Counted;
    static BYTES: AtomicUsize = AtomicUsize::new(0);
    #[global_allocator]
    static ALLOC: Counted = Counted;
    // SAFETY: all allocation and deallocation use the unchanged System layout.
    unsafe impl GlobalAlloc for Counted {
        unsafe fn alloc(&self, l: Layout) -> *mut u8 {
            let p = unsafe { System.alloc(l) };
            if !p.is_null() {
                BYTES.fetch_add(l.size(), Relaxed);
            }
            p
        }
        unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
            unsafe { System.dealloc(p, l) }
            BYTES.fetch_sub(l.size(), Relaxed);
        }
    }

    #[no_mangle]
    pub extern "C" fn r25_live() -> usize {
        BYTES.load(Relaxed)
    }

    /// # Safety
    /// Input is readable for n bytes, output disjoint and writable for cap bytes.
    #[no_mangle]
    pub unsafe extern "C" fn r25_decode(p: *const u8, n: u32, out: *mut u8, cap: u32) -> i32 {
        guard(None, || {
            if p.is_null() || out.is_null() || n as usize > container::MAX_OBJECT {
                return Err(Argument.at(0));
            }
            let input = unsafe { slice::from_raw_parts(p, n as usize) };
            let bytes = crate::decode_harness::run(input)?;
            if bytes.len() > cap as usize {
                return Err(Allocation.at(0));
            }
            unsafe { ptr::copy_nonoverlapping(bytes.as_ptr(), out, bytes.len()) };
            Ok(Some(bytes.len() as i32))
        })
        .unwrap_or_else(|| unsafe { o3e_last_error(ptr::null_mut()) }.saturating_neg())
    }
}
#[cfg(feature = "r25-harness")]
pub use decode_test::r25_live;

#[cfg(feature = "r25-harness")]
#[no_mangle]
pub extern "C" fn r25_sqrt(x: f64) -> f64 {
    fmath::sqrt(x)
}

#[cfg(feature = "r25-harness")]
#[no_mangle]
pub extern "C" fn r25_no_fma() -> u32 {
    u32::from(crate::fmath::no_fma())
}
