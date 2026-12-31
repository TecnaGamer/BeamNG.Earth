//! The species kernel's validated-input layer (tq1545 slice B, Codex r2): the only code that reads a caller's Python
//! object for species.rs. Every entry point validates ALL its inputs first (exact types, dtype, rank, lengths against
//! the batch and MAX_BATCH, strides, alignment: no allocation), then copies them (fallible reserves), then runs its
//! kernel on owned Rust data. No numpy borrow is taken (no try_readonly / as_array / cast_array): the values are read
//! at numpy's byte offsets while the GIL is held and nothing else can run, so no borrow can be held over a callback.
//!
//! Exact types only: numpy.ndarray (not a subclass), list / tuple (not a subclass), int, bool. No check here runs the
//! caller's Python code: no __index__, __bool__, __len__, __array__, __array_finalize__ (every check reads C fields:
//! the object's type pointer, the array's and its descriptor's fields). The one exception to "no Python, no GIL
//! release" is rust-numpy's one-time lazy init (below), forced before any field of any array is read.
//!
//! SAFETY (the module's two `unsafe` blocks, `data_ptr` and `read_raw`). The premises, stated plainly:
//! - Lazy init (Fable F1, tq1545b-fable-final.md): rust-numpy 0.30 fills two cells on first use in a process,
//!   PY_ARRAY_API (imports numpy: runs Python) and API_VERSION (reached through a descriptor's itemsize, has_fields,
//!   has_subarray). Each first fill takes PyO3's PyOnceLock slow path, which RELEASES THE GIL (and on reattach may run
//!   deferred decrefs, so finalizers). Left lazy, API_VERSION's fill sat between the first array's type number / kind
//!   and its shape / strides / data: a thread retyping that array in place got it accepted with another dtype's layout
//!   (up to 7 bytes read past each item). exact_array's FIRST statement, `npyffi::is_numpy_2(py)`, fills both before
//!   cast_exact and before any array field is read; after it no rust-numpy call in this layer can release the GIL or
//!   run Python (cast_exact, dtype, num, kind, byteorder, itemsize, has_fields, has_subarray, ndim, shape, strides,
//!   is_aligned and data_ptr are field reads; the cells are loads). Every array read goes through exact_array (arr1,
//!   arr2: every argument and callback reply). Witness: test_species SpeciesAbortTest.test_g (fresh process per entry
//!   point); lint: InputLayerTest.test_a9.
//! - GIL: from an entry point's first array field read to its last copy the GIL is held (no `detach`, no release once
//!   the lazy init above is done), and the module is declared `gil_used = true` (lib.rs),
//!   so a free-threaded interpreter re-enables the GIL to load it. Between the checks and the copy nothing here
//!   creates a Python object or calls Python code (no GC pass, no finalizer, no Python-level code of another thread),
//!   so no one can free, resize or retype the array under the view: those need the GIL. A Raw view borrows the &Bound
//!   of its array ('a), so the object is alive while the view exists, and it never leaves its entry point's snapshot.
//!   A free-threaded or abi3t build removes this premise: re-audit before making one.
//! - Concurrent writes: another thread already inside a GIL-released numpy C loop (a ufunc with out=) may still WRITE
//!   the same buffer while we copy it, so a snapshot can be torn (some items old, some new). Every read stays in
//!   bounds and every bit pattern is a valid value (byte arrays decoded below), the same race numpy's own copy has.
//! - Bounds: we rely on numpy's array invariant that data + sum(i_d * stride_d) lies inside the array's buffer for
//!   every index i_d < shape_d. numpy does NOT enforce it: as_strided, __array_interface__, ctypes,
//!   resize(refcheck=False) on a base or a truncated memmap file can build arrays that break it, and those arrays
//!   crash numpy itself (its own copy and np.ascontiguousarray read the same addresses). copy() reads exactly those
//!   offsets (checked isize arithmetic: overflow is an error, never a wrapped read) and nothing when an axis is 0 long.
//! - Alignment: the reads are ptr::read_unaligned (no alignment needed for soundness); unaligned arrays are refused
//!   anyway (NPY_ARRAY_ALIGNED and the data pointer % align_of), and every stride is a multiple of the item size.
//! - Values: every byte pattern is a valid u8 / i64 / f64 (NaN payloads and -0.0 copied bit for bit); bool is read as
//!   a byte, nonzero true (numpy's bool storage can hold bytes Rust's bool cannot).
//! - Read only: the layer never writes the caller's memory, so read-only arrays (writeable False) are fine; aliasing
//!   inputs (the same array twice, overlapping views) are only read.
//! - Sizes: len <= MAX_BATCH (and rows * 7 <= 7 * MAX_BATCH) checked with checked_mul before any reserve; shape *
//!   itemsize is checked for overflow in layout_ok on every axis.
//! - Strides: every axis' byte stride must be a multiple of the item size (a packed / structured field's 9 is
//!   refused). Negative strides (a reversed view: the data pointer is the logical first item, the last in memory) and
//!   zero strides (a broadcast) are VALID numpy views and are read in logical order: copy() computes each offset as
//!   numpy defines it (i * stride, checked isize arithmetic): the same addresses numpy itself reads.
//! - Zero length: when any axis is 0 long, copy() reads nothing and the data pointer is never dereferenced (it may be
//!   dangling or unaligned; layout_ok skips the alignment check then).
//! - Callbacks: no Raw view is alive when Python runs. Each entry point validates and copies every input before its
//!   kernel; a sea / koppen callback's reply is validated and copied in one expression after the call returns, before
//!   anything else runs. So a callback that resizes, retypes, frees or replaces an input (or its own reply later)
//!   cannot affect a read: every read happened before it ran, or on memory it can no longer reach.
//! - Errors: building an error (PyErr::new_err) is lazy and runs no Python, so an early return cannot run code that
//!   frees a viewed array either. The only Python objects made during validation are dtype handles (an incref of the
//!   array's own descriptor; dropping it cannot free it while the array lives).
//! - Known limits (P3, upstream rust-numpy 0.30.0, not memory errors): (F2) when numpy cannot be imported or fails
//!   rust-numpy's ABI check, the lazy init panics (`.expect`, npyffi/array.rs:143): a PanicException (a BaseException,
//!   not TypeError), process alive; unreachable on the server, which always has numpy. (F3) out of memory exactly while
//!   building a result or callback-argument array (species.rs' PyArray1::from_vec) panics the same way or passes a NULL
//!   on (rust-numpy's `.expect("Failed to create slice container")`). Neither is engineered around.

use std::marker::PhantomData;

use numpy::npyffi;
use numpy::{PyArrayDescrMethods, PyUntypedArray, PyUntypedArrayMethods};
use pyo3::exceptions::{PyMemoryError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyInt, PyList, PyTuple};

/// The most trees one call may carry (one map cell's top list: measured at most 298,992, tq1545-b-maxbatch.md; about
/// 1M at a 3 m lattice). Over it is a ValueError, never a split (conifer_odds' mean is the batch's). Exported as
/// earthfast.SPECIES_MAX_BATCH.
pub const MAX_BATCH: usize = 1 << 21;
/// The most IDs one ecoregion list may hold (RESOLVE 2017 has 847 ecoregions).
pub const MAX_IDS: usize = 4096;
/// treegenus.py's columns: the genus matrix is (n, GENUS_COLS).
pub const GENUS_COLS: usize = 7;

mod sealed {
    pub trait Sealed {}
}

/// What an array may hold: numpy's type number(s), kind, item size; Raw the bytes read, Out the Rust value.
pub trait Scalar: sealed::Sealed {
    const NUMS: &'static [i32];
    const KIND: u8;
    const SIZE: usize;
    const ALIGN: usize;
    const NAME: &'static str;
    type Raw: Copy;
    type Out: Copy;
    fn decode(raw: Self::Raw) -> Self::Out;
}

pub struct U8;
pub struct I64;
pub struct F64;
pub struct Bool;

impl sealed::Sealed for U8 {}
impl sealed::Sealed for I64 {}
impl sealed::Sealed for F64 {}
impl sealed::Sealed for Bool {}

const NPY_BOOL: i32 = npyffi::NPY_TYPES::NPY_BOOL as i32;
const NPY_UBYTE: i32 = npyffi::NPY_TYPES::NPY_UBYTE as i32;
const NPY_LONG: i32 = npyffi::NPY_TYPES::NPY_LONG as i32;
const NPY_LONGLONG: i32 = npyffi::NPY_TYPES::NPY_LONGLONG as i32;
const NPY_DOUBLE: i32 = npyffi::NPY_TYPES::NPY_DOUBLE as i32;

impl Scalar for U8 {
    const NUMS: &'static [i32] = &[NPY_UBYTE];
    const KIND: u8 = b'u';
    const SIZE: usize = 1;
    const ALIGN: usize = 1;
    const NAME: &'static str = "uint8";
    type Raw = u8;
    type Out = u8;
    fn decode(raw: u8) -> u8 {
        raw
    }
}

impl Scalar for I64 {
    // (int64 is numpy's long on Linux and long long on Windows: both, 8 bytes, kind 'i')
    const NUMS: &'static [i32] = &[NPY_LONG, NPY_LONGLONG];
    const KIND: u8 = b'i';
    const SIZE: usize = 8;
    const ALIGN: usize = std::mem::align_of::<i64>();
    const NAME: &'static str = "int64";
    type Raw = [u8; 8];
    type Out = i64;
    fn decode(raw: [u8; 8]) -> i64 {
        i64::from_ne_bytes(raw)
    }
}

impl Scalar for F64 {
    const NUMS: &'static [i32] = &[NPY_DOUBLE];
    const KIND: u8 = b'f';
    const SIZE: usize = 8;
    const ALIGN: usize = std::mem::align_of::<f64>();
    const NAME: &'static str = "float64";
    type Raw = [u8; 8];
    type Out = f64;
    fn decode(raw: [u8; 8]) -> f64 {
        f64::from_ne_bytes(raw)
    }
}

impl Scalar for Bool {
    const NUMS: &'static [i32] = &[NPY_BOOL];
    const KIND: u8 = b'b';
    const SIZE: usize = 1;
    const ALIGN: usize = 1;
    const NAME: &'static str = "bool";
    type Raw = u8;
    type Out = bool;
    fn decode(raw: u8) -> bool {
        raw != 0
    }
}

/// An array's expected length: First sets the batch's n (0 ..= MAX_BATCH), Exactly(n) must equal it.
#[derive(Clone, Copy)]
pub enum Len {
    First,
    Exactly(usize),
}

/// A validated 1-D view (nothing copied yet). Never leaves its entry point's snapshot.
pub struct Raw1<'a, S: Scalar> {
    ptr: *const u8,
    stride: isize,
    len: usize,
    _p: PhantomData<(&'a (), S)>,
}

/// A validated (rows, GENUS_COLS) float64 view.
pub struct Raw2<'a> {
    ptr: *const u8,
    strides: [isize; 2],
    rows: usize,
    _p: PhantomData<&'a ()>,
}

fn type_err(what: &str, msg: &str) -> PyErr {
    PyTypeError::new_err(format!("{what}: {msg}"))
}

fn value_err(what: &str, msg: String) -> PyErr {
    PyValueError::new_err(format!("{what}: {msg}"))
}

fn no_memory(what: &str) -> PyErr {
    PyMemoryError::new_err(format!("{what}: no memory for its copy"))
}

/// The layout predicate (pure: shape, byte strides, item size, alignment, data address): Ok or the refusal's message.
/// Every axis' stride a multiple of the item size (negative and 0 allowed; a packed or structured field view's 9-byte
/// stride is not); the data aligned; shape * item size without overflow.
pub fn layout_ok(shape: &[usize], strides: &[isize], itemsize: usize, align: usize, data: usize, aligned_flag: bool)
    -> Result<(), String> {
    if shape.len() != strides.len() {
        return Err("shape and strides differ in rank".into());
    }
    let isz = isize::try_from(itemsize).map_err(|_| "item size".to_string())?;
    if isz <= 0 {
        return Err("item size 0".into());
    }
    for &s in strides {
        if s % isz != 0 {
            return Err(format!("stride {s} is not a multiple of the item size {itemsize}: packed or structured field \
                                views are not supported: pass np.ascontiguousarray(x)"));
        }
    }
    let mut total = itemsize;
    for &d in shape {
        total = total.checked_mul(d).ok_or_else(|| "size overflows".to_string())?;
    }
    let empty = shape.contains(&0);
    if !empty && (!aligned_flag || align == 0 || data % align != 0) {
        return Err("unaligned data: pass np.ascontiguousarray(x)".into());
    }
    Ok(())
}

/// The checks common to arr1 and arr2: exact ndarray, the dtype (S's type number, kind, size, native byte order, no
/// fields, no subarray), the rank. Returns the array.
fn exact_array<'a, 'py, S: Scalar>(ob: &'a Bound<'py, PyAny>, what: &str, ndim: usize)
    -> PyResult<&'a Bound<'py, PyUntypedArray>> {
    // rust-numpy's lazy cells, PY_ARRAY_API (cast_exact's type pointer) and API_VERSION (itemsize, has_fields and
    // has_subarray below), filled FIRST (Fable F1): a first fill releases the GIL (PyOnceLock's slow path; the API's
    // also imports numpy), so it must come before anything is read from the array. Later calls: two loads.
    let _ = npyffi::is_numpy_2(ob.py());
    let a = ob
        .cast_exact::<PyUntypedArray>()
        .map_err(|_| type_err(what, "must be a numpy.ndarray (not a subclass, list or other object)"))?;
    let d = a.dtype();
    let num = d.num();
    if !S::NUMS.contains(&num) || d.kind() != S::KIND || d.itemsize() != S::SIZE
        || d.is_native_byteorder() == Some(false) || d.has_fields() || d.has_subarray() {
        return Err(PyTypeError::new_err(format!("{what}: dtype must be native {} (type number {num}, kind {:?}, \
                                                 {} bytes)", S::NAME, d.kind() as char, d.itemsize())));
    }
    if a.ndim() != ndim {
        return Err(value_err(what, format!("must be {ndim}-D, not {}-D", a.ndim())));
    }
    Ok(a)
}

/// The array's data pointer (a C field read).
fn data_ptr(a: &Bound<'_, PyUntypedArray>) -> *const u8 {
    // SAFETY: `a` is an exact numpy.ndarray (exact_array), alive for the borrow, the GIL held: its object struct's
    // fields are readable (as numpy's own PyArray::data does). The pointer is only dereferenced by read_raw.
    unsafe { (*npyffi::_PyArray_GET_ITEM_DATA(a.as_array_ptr())).data as *const u8 }
}

/// One item at base + off.
#[inline(always)]
fn read_raw<S: Scalar>(base: *const u8, off: isize) -> S::Out {
    // SAFETY: base and off come from a Raw1 / Raw2 view validated by layout_ok while the GIL is held, with no Python
    // run since: off = sum(i_d * stride_d) for in-shape indices (checked arithmetic), inside the array's buffer for
    // S::SIZE bytes by numpy's array invariant (the premise in the header: an array that breaks it crashes numpy's own
    // copy the same way). read_unaligned: no alignment assumed; Raw is a byte array, valid for any bits (a torn read
    // from a concurrent writer is still a valid value).
    S::decode(unsafe { std::ptr::read_unaligned(base.wrapping_offset(off) as *const S::Raw) })
}

/// A 1-D array of S, validated (no copy, no allocation).
pub fn arr1<'a, S: Scalar>(ob: &'a Bound<'_, PyAny>, what: &str, len: Len) -> PyResult<Raw1<'a, S>> {
    let a = exact_array::<S>(ob, what, 1)?;
    let n = a.shape()[0];
    match len {
        Len::First if n > MAX_BATCH => {
            return Err(value_err(what, format!("{n} items, more than SPECIES_MAX_BATCH {MAX_BATCH}")));
        }
        Len::Exactly(want) if n != want => {
            return Err(value_err(what, format!("{n} items, the batch has {want}")));
        }
        _ => {}
    }
    let ptr = data_ptr(a);
    layout_ok(a.shape(), a.strides(), S::SIZE, S::ALIGN, ptr as usize, a.is_aligned()).map_err(|m| value_err(what, m))?;
    Ok(Raw1 { ptr, stride: a.strides()[0], len: n, _p: PhantomData })
}

/// arr1, or None for None (an optional argument).
pub fn arr1_opt<'a, S: Scalar>(ob: Option<&'a Bound<'_, PyAny>>, what: &str, len: Len)
    -> PyResult<Option<Raw1<'a, S>>> {
    match ob {
        None => Ok(None),
        Some(o) if o.is_none() => Ok(None),
        Some(o) => Ok(Some(arr1::<S>(o, what, len)?)),
    }
}

/// A (rows, GENUS_COLS) float64 array, validated per axis (a (7, n) array has 7n items too).
pub fn arr2<'a>(ob: &'a Bound<'_, PyAny>, what: &str, rows: usize) -> PyResult<Raw2<'a>> {
    let a = exact_array::<F64>(ob, what, 2)?;
    let sh = a.shape();
    if sh[0] != rows || sh[1] != GENUS_COLS {
        return Err(value_err(what, format!("shape ({}, {}), not ({rows}, {GENUS_COLS})", sh[0], sh[1])));
    }
    rows.checked_mul(GENUS_COLS).ok_or_else(|| value_err(what, "size overflows".into()))?;
    let ptr = data_ptr(a);
    layout_ok(sh, a.strides(), F64::SIZE, F64::ALIGN, ptr as usize, a.is_aligned()).map_err(|m| value_err(what, m))?;
    let st = a.strides();
    Ok(Raw2 { ptr, strides: [st[0], st[1]], rows, _p: PhantomData })
}

impl<S: Scalar> Raw1<'_, S> {
    pub fn len(&self) -> usize {
        self.len
    }

    /// The values in logical order (fallible reserve: MemoryError).
    pub fn copy(&self, what: &str) -> PyResult<Vec<S::Out>> {
        let mut v: Vec<S::Out> = Vec::new();
        v.try_reserve_exact(self.len).map_err(|_| no_memory(what))?;
        let mut off: isize = 0;
        for i in 0..self.len {
            if i > 0 {
                off = off.checked_add(self.stride).ok_or_else(|| value_err(what, "offset overflows".into()))?;
            }
            v.push(read_raw::<S>(self.ptr, off));
        }
        Ok(v)
    }
}

impl Raw2<'_> {
    /// The values in row-major logical order: v[i * GENUS_COLS + j], whatever the memory order.
    pub fn copy(&self, what: &str) -> PyResult<Vec<f64>> {
        let total = self.rows.checked_mul(GENUS_COLS).ok_or_else(|| value_err(what, "size overflows".into()))?;
        let mut v: Vec<f64> = Vec::new();
        v.try_reserve_exact(total).map_err(|_| no_memory(what))?;
        let ovf = || value_err(what, "offset overflows".into());
        for i in 0..self.rows {
            let row = (i as isize).checked_mul(self.strides[0]).ok_or_else(ovf)?;
            for j in 0..GENUS_COLS {
                let off = row.checked_add((j as isize).checked_mul(self.strides[1]).ok_or_else(ovf)?).ok_or_else(ovf)?;
                v.push(read_raw::<F64>(self.ptr, off));
            }
        }
        Ok(v)
    }
}

/// The items of an exact list or tuple, at most `max` (checked before anything is reserved).
fn exact_items<'py>(ob: &Bound<'py, PyAny>, what: &str, max: usize) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let too_long = |len: usize| value_err(what, format!("{len} items, at most {max}"));
    let mut out: Vec<Bound<'py, PyAny>> = Vec::new();
    if let Ok(l) = ob.cast_exact::<PyList>() {
        let len = l.len();
        if len > max {
            return Err(too_long(len));
        }
        out.try_reserve_exact(len).map_err(|_| no_memory(what))?;
        for i in 0..len {
            out.push(l.get_item(i)?);
        }
    } else if let Ok(t) = ob.cast_exact::<PyTuple>() {
        let len = t.len();
        if len > max {
            return Err(too_long(len));
        }
        out.try_reserve_exact(len).map_err(|_| no_memory(what))?;
        for i in 0..len {
            out.push(t.get_item(i)?);
        }
    } else {
        return Err(type_err(what, "must be a list or tuple (not a subclass)"));
    }
    Ok(out)
}

/// An ecoregion ID list: an exact list or tuple of at most MAX_IDS exact ints within int64 (bool, numpy ints and
/// objects with __index__ are refused: __index__ is never called).
pub fn ids(ob: &Bound<'_, PyAny>, what: &str) -> PyResult<Vec<i64>> {
    let items = exact_items(ob, what, MAX_IDS)?;
    let mut v: Vec<i64> = Vec::new();
    v.try_reserve_exact(items.len()).map_err(|_| no_memory(what))?;
    for it in &items {
        if !it.is_exact_instance_of::<PyInt>() {
            return Err(type_err(what, "IDs must be int (not bool, a numpy integer or an int subclass)"));
        }
        // (an exact int: PyLong_AsLong reads its digits, no Python runs)
        let x: i64 = it.extract().map_err(|_| value_err(what, "an ID outside int64".into()))?;
        v.push(x);
    }
    Ok(v)
}

/// K ID lists: an exact list or tuple of exactly K lists (each as ids()).
pub fn id_sets<const K: usize>(ob: &Bound<'_, PyAny>, what: &str) -> PyResult<[Vec<i64>; K]> {
    let items = exact_items(ob, what, K)?;
    if items.len() != K {
        return Err(value_err(what, format!("needs {K} ID lists, not {}", items.len())));
    }
    let mut out: [Vec<i64>; K] = std::array::from_fn(|_| Vec::new());
    for (k, it) in items.iter().enumerate() {
        out[k] = ids(it, what)?;
    }
    Ok(out)
}

/// An exact bool (True / False: np.bool_, ints and objects with __bool__ are refused).
pub fn flag(ob: &Bound<'_, PyAny>, what: &str) -> PyResult<bool> {
    let b = ob.cast_exact::<PyBool>().map_err(|_| type_err(what, "must be True or False"))?;
    Ok(b.is_true())
}

/// A callable (PyCallable_Check: the type's call slot; nothing is called).
pub fn callable<'a, 'py>(ob: &'a Bound<'py, PyAny>, what: &str) -> PyResult<&'a Bound<'py, PyAny>> {
    if ob.is_callable() { Ok(ob) } else { Err(type_err(what, "must be callable")) }
}

/// n copies of fill (fallible).
pub fn try_vec<T: Clone>(n: usize, fill: T) -> PyResult<Vec<T>> {
    let mut v: Vec<T> = Vec::new();
    v.try_reserve_exact(n).map_err(|_| no_memory("species"))?;
    v.resize(n, fill);
    Ok(v)
}

/// The iterator's items, at most at_most (reserved first, fallibly); one more is a RuntimeError (a bug: never a
/// silent regrow).
pub fn try_from_iter<T>(at_most: usize, it: impl Iterator<Item = T>) -> PyResult<Vec<T>> {
    let mut v: Vec<T> = Vec::new();
    v.try_reserve_exact(at_most).map_err(|_| no_memory("species"))?;
    for x in it {
        if v.len() == at_most {
            return Err(PyRuntimeError::new_err("species: internal: a buffer over its bound"));
        }
        v.push(x);
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn species_pyin_layout_predicate() {
        // (contiguous, reversed, zero stride, an aligned-struct field's 16)
        for s in [8isize, -8, 0, 16, 24] {
            assert!(layout_ok(&[5], &[s], 8, 8, 64, true).is_ok(), "stride {s}");
        }
        // (a packed field's 9, 12, 4 for 8-byte items, -9)
        for s in [9isize, 12, 4, -9, 1] {
            assert!(layout_ok(&[5], &[s], 8, 8, 64, true).is_err(), "stride {s}");
        }
        // (an odd or 4-aligned pointer; the aligned flag off)
        assert!(layout_ok(&[5], &[8], 8, 8, 65, true).is_err());
        assert!(layout_ok(&[5], &[8], 8, 8, 68, true).is_err());
        assert!(layout_ok(&[5], &[8], 8, 8, 64, false).is_err());
        // (zero length: no pointer is read, any address)
        assert!(layout_ok(&[0], &[8], 8, 8, 65, false).is_ok());
        // (bytes: any stride, any address)
        for s in [1isize, 9, -3, 0] {
            assert!(layout_ok(&[5], &[s], 1, 1, 65, true).is_ok(), "byte stride {s}");
        }
        // (2-D: every axis, overflow)
        assert!(layout_ok(&[3, 7], &[56, 8], 8, 8, 64, true).is_ok());
        assert!(layout_ok(&[3, 7], &[8, 24], 8, 8, 64, true).is_ok());
        assert!(layout_ok(&[3, 7], &[63, 9], 8, 8, 64, true).is_err());
        assert!(layout_ok(&[1 << 62, 1 << 62], &[8, 8], 8, 8, 64, true).is_err());
    }

    #[test]
    fn species_pyin_try_from_iter_bound() {
        assert_eq!(try_from_iter(3, 0..3).unwrap(), vec![0, 1, 2]);
        assert_eq!(try_from_iter(3, 0..2).unwrap(), vec![0, 1]);
        assert!(try_from_iter(3, 0..4).is_err());
        assert_eq!(try_vec(4, 1.5f64).unwrap(), vec![1.5; 4]);
    }

    fn raw1<S: Scalar>(ptr: *const u8, stride: isize, len: usize) -> Raw1<'static, S> {
        Raw1 { ptr, stride, len, _p: PhantomData }
    }

    /// The two unsafe blocks' read path (read_raw via Raw1 / Raw2::copy) over a Rust buffer laid out as numpy would:
    /// contiguous, reversed (data pointer at the last item, negative stride), zero stride, step 3, an odd base address
    /// (read_unaligned), zero length with a dangling pointer (nothing read), a 2-D Fortran and a reversed-rows view.
    /// Under Miri (`cargo +nightly miri test --lib species_pyin`) every read is checked against the buffer's bounds.
    #[test]
    fn species_pyin_copy_reads_numpy_layouts() {
        let vals = [1.5f64, -0.0, f64::from_bits(0x7ff8_0000_dead_beef), 4.25, -7.0];
        // one byte of slack in front: the odd-address case
        let mut buf = vec![0u8; 1 + 8 * 3 * vals.len()];
        let put = |buf: &mut Vec<u8>, at: usize, x: f64| buf[at..at + 8].copy_from_slice(&x.to_ne_bytes());
        let bits = |v: Vec<f64>| v.into_iter().map(f64::to_bits).collect::<Vec<_>>();
        let want: Vec<u64> = vals.iter().map(|x| x.to_bits()).collect();
        for (i, &x) in vals.iter().enumerate() {
            put(&mut buf, 1 + 8 * i, x);
        }
        let p = buf.as_ptr();
        // contiguous at an odd address
        assert_eq!(bits(raw1::<F64>(p.wrapping_add(1), 8, 5).copy("t").unwrap()), want);
        // reversed: the view's data pointer is the last item, stride -8 (reads items 4, 3, .., 0)
        let rev: Vec<u64> = want.iter().rev().copied().collect();
        assert_eq!(bits(raw1::<F64>(p.wrapping_add(1 + 32), -8, 5).copy("t").unwrap()), rev);
        // zero stride (a broadcast): item 3 five times
        assert_eq!(bits(raw1::<F64>(p.wrapping_add(1 + 24), 0, 5).copy("t").unwrap()), vec![want[3]; 5]);
        // zero length: a dangling pointer is never read
        assert!(raw1::<F64>(std::ptr::NonNull::<u8>::dangling().as_ptr(), -8, 0).copy("t").unwrap().is_empty());
        // step 3 (and -3 from the far end)
        let mut b3 = vec![0u8; 8 * 3 * vals.len()];
        for (i, &x) in vals.iter().enumerate() {
            put(&mut b3, 24 * i, x);
        }
        assert_eq!(bits(raw1::<F64>(b3.as_ptr(), 24, 5).copy("t").unwrap()), want);
        assert_eq!(bits(raw1::<F64>(b3.as_ptr().wrapping_add(24 * 4), -24, 5).copy("t").unwrap()), rev);
        // int64 / uint8 / bool (bool: any nonzero byte is true)
        let ib: Vec<u8> = [i64::MIN, -1, 0, i64::MAX].iter().flat_map(|x| x.to_ne_bytes()).collect();
        assert_eq!(raw1::<I64>(ib.as_ptr(), 8, 4).copy("t").unwrap(), vec![i64::MIN, -1, 0, i64::MAX]);
        let bb = [0u8, 1, 2, 255];
        assert_eq!(raw1::<Bool>(bb.as_ptr().wrapping_add(3), -1, 4).copy("t").unwrap(), vec![true, true, true, false]);
        assert_eq!(raw1::<U8>(bb.as_ptr(), 2, 2).copy("t").unwrap(), vec![0, 2]);
        // 2-D (rows, 7): C order, Fortran order, rows reversed, a broadcast row (stride 0)
        let rows = 3;
        let m: Vec<f64> = (0..rows * GENUS_COLS).map(|k| k as f64 + 0.5).collect();
        let c: Vec<u8> = m.iter().flat_map(|x| x.to_ne_bytes()).collect();
        let r2 = |ptr: *const u8, s0: isize, s1: isize| Raw2 { ptr, strides: [s0, s1], rows, _p: PhantomData };
        assert_eq!(r2(c.as_ptr(), 56, 8).copy("t").unwrap(), m);
        let f: Vec<u8> = (0..GENUS_COLS).flat_map(|j| (0..rows).map(move |i| i * GENUS_COLS + j))
            .flat_map(|k| m[k].to_ne_bytes()).collect();
        assert_eq!(r2(f.as_ptr(), 8, 8 * rows as isize).copy("t").unwrap(), m);
        let rr: Vec<f64> = (0..rows).rev().flat_map(|i| m[i * GENUS_COLS..(i + 1) * GENUS_COLS].to_vec()).collect();
        assert_eq!(r2(c.as_ptr().wrapping_add(56 * (rows - 1)), -56, 8).copy("t").unwrap(), rr);
        let one: Vec<f64> = (0..rows).flat_map(|_| m[..GENUS_COLS].to_vec()).collect();
        assert_eq!(r2(c.as_ptr(), 0, 8).copy("t").unwrap(), one);
    }
}
