//! Native decoder for the offline x86_64 builder. Pin the CI package, its codec
//! dependencies and definitions, and pass the exact API version and library hash.
use super::gfs::{GfsRange, Plane, NI, NJ};
use libloading::Library;
use sha2::{Digest, Sha256};
use std::env;
use std::ffi::{c_char, c_double, c_int, c_long, c_void, CStr, OsString};
use std::fs::{self, File};
use std::io::{self, Read};
use std::marker::PhantomData;
use std::path::{Path, PathBuf};
use std::ptr::{self, NonNull};

type NewHandle = unsafe extern "C" fn(*mut c_void, *const c_void, usize) -> *mut c_void;
type DeleteHandle = unsafe extern "C" fn(*mut c_void) -> c_int;
type GetLong = unsafe extern "C" fn(*const c_void, *const c_char, *mut c_long) -> c_int;
type GetDouble = unsafe extern "C" fn(*const c_void, *const c_char, *mut c_double) -> c_int;
type SetDouble = unsafe extern "C" fn(*mut c_void, *const c_char, c_double) -> c_int;
type GetSize = unsafe extern "C" fn(*const c_void, *const c_char, *mut usize) -> c_int;
type GetArray =
    unsafe extern "C" fn(*const c_void, *const c_char, *mut c_double, *mut usize) -> c_int;
type GetVersion = unsafe extern "C" fn() -> c_long;

const DEFINITION_PATH: &str = "ECCODES_DEFINITION_PATH";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EccodesLibraryHash {
    pub path: PathBuf,
    pub soname: Option<String>,
    pub sha256: [u8; 32],
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EccodesSourceHashes {
    pub library_sha256: [u8; 32],
    pub definitions_sha256: [u8; 32],
    /// Linux file-backed executable mappings, excluding the process binary and ecCodes itself.
    /// Sorted by path. This includes codecs and other shared dependencies of the process,
    /// even when already loaded before ecCodes. Empty on other operating systems.
    pub shared_libraries: Vec<EccodesLibraryHash>,
}

/// Use on one thread in a dedicated builder process. ecCodes uses a process-wide
/// default context, including the definitions path configured by open.
pub struct Eccodes {
    new_handle: NewHandle,
    delete_handle: DeleteHandle,
    get_long: GetLong,
    get_double: GetDouble,
    set_double: SetDouble,
    get_size: GetSize,
    get_array: GetArray,
    hashes: EccodesSourceHashes,
    definitions_path: PathBuf,
    _single_thread: PhantomData<*const ()>,
    _library: Library,
    #[cfg(target_os = "linux")]
    _library_file: File,
}

impl Eccodes {
    /// # Safety
    /// Use a trusted, immutable CI installation for the library, definitions and
    /// dependencies. Keep the files and paths stable through decoding. The process
    /// must start with an unused ecCodes context. If ECCODES_DEFINITION_PATH is
    /// absent, open sets it for the process lifetime. On Unix the caller must ensure
    /// it is safe to mutate the process environment, by calling in a single-threaded
    /// process before starting any other threads.
    /// On Linux, install codec dependencies on the system loader path. The main
    /// library is loaded through /proc/self/fd and LD_* overrides are rejected.
    pub unsafe fn open(
        path: &Path,
        api_version: u64,
        expected_library_sha256: [u8; 32],
        definitions_path: &Path,
    ) -> Result<Eccodes, String> {
        assert!(
            cfg!(target_arch = "x86_64"),
            "ecCodes decoding is pinned to x86_64 to avoid cross-architecture FMA differences"
        );
        if !path.is_absolute() {
            return Err("ecCodes library path must be absolute".into());
        }
        if !definitions_path.is_absolute()
            || !env::split_paths(definitions_path).eq([definitions_path.to_path_buf()])
        {
            return Err("ecCodes definitions must be one absolute directory".into());
        }
        let configured = check_environment(definitions_path, env::vars_os())?;
        let library_file = open_pinned_library(path, expected_library_sha256)?;
        let definitions_sha256 = definitions_sha256(definitions_path)
            .map_err(|e| format!("hashing ecCodes definitions: {e}"))?;
        if !configured {
            // SAFETY: the caller ensures exclusive environment access when configuring ecCodes.
            unsafe { env::set_var(DEFINITION_PATH, definitions_path) };
        }
        #[cfg(target_os = "linux")]
        let load_path = library_fd_path(&library_file);
        #[cfg(not(target_os = "linux"))]
        let load_path = path;
        let library =
            unsafe { Library::new(load_path) }.map_err(|e| format!("loading ecCodes: {e}"))?;
        let version: GetVersion = unsafe { symbol(&library, b"codes_get_api_version\0") }?;
        let actual = unsafe { version() };
        if u64::try_from(actual).ok() != Some(api_version) {
            return Err(format!(
                "ecCodes API version {actual}, expected {api_version}"
            ));
        }
        #[cfg(target_os = "linux")]
        let shared_libraries = mapped_libraries(&library_file)
            .map_err(|e| format!("hashing mapped ecCodes dependencies: {e}"))?;
        #[cfg(not(target_os = "linux"))]
        let shared_libraries = Vec::new();
        unsafe {
            Ok(Self {
                new_handle: symbol(&library, b"codes_handle_new_from_message_copy\0")?,
                delete_handle: symbol(&library, b"codes_handle_delete\0")?,
                get_long: symbol(&library, b"codes_get_long\0")?,
                get_double: symbol(&library, b"codes_get_double\0")?,
                set_double: symbol(&library, b"codes_set_double\0")?,
                get_size: symbol(&library, b"codes_get_size\0")?,
                get_array: symbol(&library, b"codes_get_double_array\0")?,
                hashes: EccodesSourceHashes {
                    library_sha256: expected_library_sha256,
                    definitions_sha256,
                    shared_libraries,
                },
                definitions_path: definitions_path.to_path_buf(),
                _single_thread: PhantomData,
                _library: library,
                #[cfg(target_os = "linux")]
                _library_file: library_file,
            })
        }
    }

    /// SHA-256 of the library bytes verified before loading, for the manifest sources.
    pub fn library_sha256(&self) -> [u8; 32] {
        self.hashes.library_sha256
    }

    /// SHA-256 of the pinned definitions tree, for the manifest sources.
    pub fn definitions_sha256(&self) -> [u8; 32] {
        self.hashes.definitions_sha256
    }

    /// Decoder hashes and the mapped-library inventory for dependency pins and provenance.
    pub fn source_hashes(&self) -> &EccodesSourceHashes {
        &self.hashes
    }

    /// Recheck the definitions tree after the final decode, before publishing outputs.
    /// ecCodes reads definitions lazily.
    pub fn verify_after(&self) -> Result<(), String> {
        verify_definitions(&self.definitions_path, self.definitions_sha256())
    }

    pub(super) fn decode(
        &self,
        cycle: u32,
        lead: u8,
        range: &GfsRange,
        body: &[u8],
    ) -> Result<Plane, String> {
        let info = format!("GFS f{lead:03} {} {}", range.parameter, range.level);
        let result = (|| {
            let grib = self.message(GribMessage::parse(body)?)?;
            let spec = range.spec();
            let [discipline, category, parameter, surface] = spec.grib;
            for (key, expected) in [
                (c"centre", 7),
                (c"dataDate", i64::from(cycle / 100)),
                (c"dataTime", i64::from(cycle % 100 * 100)),
                (c"second", 0),
                (c"gridDefinitionTemplateNumber", 0),
                (c"Ni", NI as i64),
                (c"Nj", NJ as i64),
                (c"numberOfDataPoints", (NI * NJ) as i64),
                (c"basicAngleOfTheInitialProductionDomain", 0),
                (c"latitudeOfFirstGridPoint", 90_000_000),
                (c"latitudeOfLastGridPoint", -90_000_000),
                (c"longitudeOfFirstGridPoint", 0),
                (c"longitudeOfLastGridPoint", 359_750_000),
                (c"iDirectionIncrement", 250_000),
                (c"jDirectionIncrement", 250_000),
                (c"scanningMode", 0),
                (c"discipline", discipline),
                (c"parameterCategory", category),
                (c"typeOfFirstFixedSurface", surface),
                (c"typeOfSecondFixedSurface", 255),
                (c"level", spec.height),
                (c"startStep", i64::from(range.start_hour)),
                (c"endStep", i64::from(lead)),
            ] {
                grib.expect(key, expected)?;
            }
            let number = grib.long(c"parameterNumber")?;
            // NOAA's historical local shortwave code and the WMO code have the same units.
            if number != parameter && !(spec.name == "DSWRF" && number == 192) {
                return Err(format!("unexpected GRIB parameter {number}"));
            }
            if spec.average {
                grib.expect(c"numberOfTimeRange", 1)?;
                grib.expect(c"typeOfStatisticalProcessing", 0)?;
                grib.expect(c"indicatorOfUnitForTimeRange", 1)?;
                grib.expect(c"lengthOfTimeRange", i64::from(lead - range.start_hour))?;
            } else {
                grib.expect(c"productDefinitionTemplateNumber", 0)?;
            }
            grib.expect(c"stepUnits", 1)?;
            let error = if spec.uses_packing_error() {
                grib.packing_error()?
            } else {
                0.0
            };
            if !error.is_finite() || error < 0.0 {
                return Err("invalid GRIB packing error".into());
            }
            Ok(Plane {
                values: grib.values(NI * NJ)?,
                start: range.start_hour,
                error,
            })
        })();
        result.map_err(|e: String| format!("{info}: {e}"))
    }

    pub(crate) fn message(&self, message: GribMessage<'_>) -> Result<Handle<'_>, String> {
        let body = message.body;
        // ecCodes copies the message and owns it until Handle is dropped.
        let ptr = unsafe { (self.new_handle)(ptr::null_mut(), body.as_ptr().cast(), body.len()) };
        let ptr = NonNull::new(ptr).ok_or("ecCodes could not parse GRIB2")?;
        Ok(Handle { ptr, api: self })
    }
}

#[derive(Clone, Copy)]
pub(crate) struct GribMessage<'a> {
    body: &'a [u8],
    #[cfg(feature = "cloudmodel")]
    sections: [&'a [u8]; 8],
}

impl<'a> GribMessage<'a> {
    pub(crate) fn parse(body: &'a [u8]) -> Result<Self, String> {
        if body.len() < 20
            || &body[..4] != b"GRIB"
            || body[7] != 2
            || !body.ends_with(b"7777")
            || u64::from_be_bytes(body[8..16].try_into().unwrap()) != body.len() as u64
        {
            return Err("byte range is not exactly one GRIB2 message".into());
        }
        // An idx range must contain exactly one field. Reject multiple data sections
        // before handing the message to the C decoder, which reads the first field.
        let mut sections = &body[16..body.len() - 4];
        #[cfg(feature = "cloudmodel")]
        let mut parts: [&[u8]; 8] = [&[]; 8];
        for id in 1..=7 {
            if id == 2 && sections.get(4) != Some(&2) {
                continue;
            }
            let size = sections
                .get(..4)
                .map(|s| u32::from_be_bytes(s.try_into().unwrap()))
                .unwrap_or_default() as usize;
            if size < 5 || size > sections.len() || sections[4] != id {
                return Err("invalid GRIB2 section layout".into());
            }
            #[cfg(feature = "cloudmodel")]
            {
                parts[id as usize] = &sections[..size];
            }
            sections = &sections[size..];
        }
        if !sections.is_empty() {
            return Err("multiple GRIB2 fields in one byte range".into());
        }
        Ok(Self {
            body,
            #[cfg(feature = "cloudmodel")]
            sections: parts,
        })
    }

    #[cfg(feature = "cloudmodel")]
    pub(crate) fn section(self, id: usize) -> &'a [u8] {
        self.sections[id]
    }

    #[cfg(feature = "cloudmodel")]
    pub(crate) fn discipline(self) -> u8 {
        self.body[6]
    }
}

fn check_environment(
    definitions_path: &Path,
    variables: impl Iterator<Item = (OsString, OsString)>,
) -> Result<bool, String> {
    let mut configured = false;
    for (name, value) in variables {
        let name = name.to_string_lossy();
        let upper = name.to_ascii_uppercase();
        if name == DEFINITION_PATH || (cfg!(windows) && upper == DEFINITION_PATH) {
            if Path::new(&value) != definitions_path {
                return Err(format!("ecCodes environment override {name} is forbidden"));
            }
            configured = true;
        } else if upper.starts_with("ECCODES_")
            || upper.starts_with("GRIB_")
            || upper.starts_with("GRIBAPI_")
        {
            return Err(format!("ecCodes environment override {name} is forbidden"));
        } else if upper.starts_with("LD_") {
            return Err(format!(
                "dynamic loader environment override {name} is forbidden"
            ));
        }
    }
    Ok(configured)
}

fn open_pinned_library(path: &Path, expected_sha256: [u8; 32]) -> Result<File, String> {
    let file = File::open(path).map_err(|e| format!("opening ecCodes library: {e}"))?;
    let actual = file_sha256(&file).map_err(|e| format!("hashing ecCodes library: {e}"))?;
    if actual != expected_sha256 {
        return Err("ecCodes library SHA-256 mismatch".into());
    }
    Ok(file)
}

#[cfg(target_os = "linux")]
fn library_fd_path(file: &File) -> PathBuf {
    use std::os::fd::AsRawFd;

    PathBuf::from(format!("/proc/self/fd/{}", file.as_raw_fd()))
}

#[cfg(target_os = "linux")]
fn mapped_libraries(library: &File) -> io::Result<Vec<EccodesLibraryHash>> {
    use std::collections::BTreeMap;
    use std::os::unix::{ffi::OsStrExt, fs::MetadataExt};

    let library_path = fs::read_link(library_fd_path(library))?;
    let library_inode = library.metadata()?.ino();
    let executable_path = fs::read_link("/proc/self/exe")?;
    let invalid_map =
        || io::Error::new(io::ErrorKind::InvalidData, "invalid /proc/self/maps entry");
    let maps = fs::read("/proc/self/maps")?;
    let mut paths = BTreeMap::new();
    let mut found_library = false;
    for line in maps
        .split(|&byte| byte == b'\n')
        .filter(|line| !line.is_empty())
    {
        let mut fields = line.splitn(6, |&byte| byte == b' ');
        let [_, permissions, _, _, inode, path] =
            std::array::from_fn(|_| fields.next().unwrap_or_default());
        let path = path.trim_ascii_start();
        if permissions.get(2) != Some(&b'x') || !path.starts_with(b"/") {
            continue;
        }
        let inode = std::str::from_utf8(inode)
            .ok()
            .and_then(|inode| inode.parse::<u64>().ok())
            .ok_or_else(invalid_map)?;
        let path = Path::new(std::ffi::OsStr::from_bytes(path));
        if path == library_path && inode == library_inode {
            found_library = true;
        } else if path != executable_path
            && paths
                .insert(path, inode)
                .is_some_and(|previous| previous != inode)
        {
            return Err(invalid_map());
        }
    }
    if !found_library {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "pinned ecCodes file is not mapped",
        ));
    }
    // Compare the map's path and inode to the opened file before hashing. The
    // device in maps can differ from st_dev on filesystems such as Btrfs.
    paths
        .into_iter()
        .map(|(path, inode)| {
            let file = File::open(path)
                .map_err(|e| io::Error::new(e.kind(), format!("{}: {e}", path.display())))?;
            if file.metadata()?.ino() != inode || fs::read_link(library_fd_path(&file))? != path {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("mapped library changed: {}", path.display()),
                ));
            }
            Ok(EccodesLibraryHash {
                path: path.to_path_buf(),
                soname: elf_soname(&file)?,
                sha256: file_sha256(&file)?,
            })
        })
        .collect()
}

/// Read DT_SONAME from the verified mapping's file. The loader uses program
/// headers, so this also works for libraries with stripped section headers.
#[cfg(target_os = "linux")]
fn elf_soname(file: &File) -> io::Result<Option<String>> {
    use std::os::unix::fs::FileExt;

    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid ELF SONAME metadata");
    let u16le = |b: &[u8]| u16::from_le_bytes(b.try_into().unwrap());
    let u32le = |b: &[u8]| u32::from_le_bytes(b.try_into().unwrap());
    let u64le = |b: &[u8]| u64::from_le_bytes(b.try_into().unwrap());
    let mut header = [0; 64];
    if file.read_at(&mut header, 0)? < 4 || &header[..4] != b"\x7fELF" {
        return Ok(None);
    }
    file.read_exact_at(&mut header, 0)?;
    if header[4..7] != [2, 1, 1] || u16le(&header[54..56]) != 56 {
        return Err(invalid());
    }
    let phoff = u64le(&header[32..40]);
    let mut loads = Vec::new();
    let mut dynamic = None;
    for i in 0..u64::from(u16le(&header[56..58])) {
        let mut ph = [0; 56];
        file.read_exact_at(&mut ph, phoff.checked_add(i * 56).ok_or_else(invalid)?)?;
        let offset = u64le(&ph[8..16]);
        let addr = u64le(&ph[16..24]);
        let size = u64le(&ph[32..40]);
        match u32le(&ph[..4]) {
            1 => loads.push((offset, addr, size)), // PT_LOAD
            2 => dynamic = Some((offset, size)),   // PT_DYNAMIC
            _ => {}
        }
    }
    let Some((offset, size)) = dynamic else {
        return Ok(None);
    };
    let (mut strings, mut strings_len, mut soname) = (None, None, None);
    for i in 0..size / 16 {
        let mut entry = [0; 16];
        file.read_exact_at(&mut entry, offset.checked_add(i * 16).ok_or_else(invalid)?)?;
        let value = u64le(&entry[8..]);
        match u64le(&entry[..8]) {
            0 => break,                      // DT_NULL
            5 => strings = Some(value),      // DT_STRTAB
            10 => strings_len = Some(value), // DT_STRSZ
            14 => soname = Some(value),      // DT_SONAME
            _ => {}
        }
    }
    let Some(soname) = soname else {
        return Ok(None);
    };
    let addr = strings
        .and_then(|a| a.checked_add(soname))
        .ok_or_else(invalid)?;
    let len = strings_len
        .and_then(|len| len.checked_sub(soname))
        .ok_or_else(invalid)?;
    let (offset, available) = loads
        .into_iter()
        .find_map(|(off, start, size)| {
            let delta = addr.checked_sub(start)?;
            if delta >= size {
                return None;
            }
            Some((off.checked_add(delta)?, size - delta))
        })
        .ok_or_else(invalid)?;
    let mut name = [0; 256];
    let n = len.min(available).min(name.len() as u64) as usize;
    file.read_exact_at(&mut name[..n], offset)?;
    let cstr = CStr::from_bytes_until_nul(&name[..n]).map_err(|_| invalid())?;
    Ok(Some(cstr.to_str().map_err(|_| invalid())?.to_owned()))
}

fn file_sha256(mut file: &File) -> io::Result<[u8; 32]> {
    if !file.metadata()?.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "expected a regular file",
        ));
    }
    let mut bytes = [0; 16 * 1024];
    let mut hash = Sha256::new();
    loop {
        let count = file.read(&mut bytes)?;
        if count == 0 {
            return Ok(hash.finalize().into());
        }
        hash.update(&bytes[..count]);
    }
}

fn definitions_sha256(path: &Path) -> io::Result<[u8; 32]> {
    let mut hash = Sha256::new();
    hash.update(b"eccodes-definitions-v1\0");
    hash_definitions(path, "", &mut hash)?;
    Ok(hash.finalize().into())
}

fn verify_definitions(path: &Path, expected_sha256: [u8; 32]) -> Result<(), String> {
    let actual =
        definitions_sha256(path).map_err(|e| format!("rehashing ecCodes definitions: {e}"))?;
    if actual != expected_sha256 {
        return Err("ecCodes definitions SHA-256 changed during decoding".into());
    }
    Ok(())
}

// Hash sorted UTF-8 names in depth-first order. Each entry contributes a type byte,
// the u64 LE length of its slash-separated relative path, and the path bytes.
// A file also contributes its 32-byte content hash. Refuse links within the tree.
fn hash_definitions(path: &Path, prefix: &str, hash: &mut Sha256) -> io::Result<()> {
    let mut entries = fs::read_dir(path)?
        .map(|entry| {
            let entry = entry?;
            let name = entry.file_name().into_string().map_err(|_| {
                io::Error::new(io::ErrorKind::InvalidData, "non-UTF-8 definitions filename")
            })?;
            Ok((name, entry))
        })
        .collect::<io::Result<Vec<_>>>()?;
    entries.sort_unstable_by(|a, b| a.0.cmp(&b.0));
    for (name, entry) in entries {
        let relative = format!("{prefix}{name}");
        let kind = entry.file_type()?;
        let tag = if kind.is_dir() {
            b'D'
        } else if kind.is_file() {
            b'F'
        } else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("unsupported entry in definitions tree: {relative}"),
            ));
        };
        hash.update([tag]);
        hash.update((relative.len() as u64).to_le_bytes());
        hash.update(relative.as_bytes());
        if kind.is_dir() {
            hash_definitions(&entry.path(), &format!("{relative}/"), hash)?;
        } else {
            hash.update(file_sha256(&File::open(entry.path())?)?);
        }
    }
    Ok(())
}

unsafe fn symbol<T: Copy>(library: &Library, name: &[u8]) -> Result<T, String> {
    unsafe { library.get::<T>(name) }
        .map(|symbol| *symbol)
        .map_err(|e| format!("ecCodes symbol: {e}"))
}

pub(crate) struct Handle<'a> {
    ptr: NonNull<c_void>,
    api: &'a Eccodes,
}

impl Drop for Handle<'_> {
    fn drop(&mut self) {
        unsafe { (self.api.delete_handle)(self.ptr.as_ptr()) };
    }
}

/// GRIB_NOT_FOUND in grib_api.h.
const KEY_NOT_FOUND: c_int = -10;

/// Powers of ten that f64 represents exactly (5^22 < 2^53).
const POW10: [f64; 23] = {
    let mut table = [1.0; 23];
    let mut power: u128 = 1;
    let mut i = 1;
    while i < table.len() {
        power *= 10;
        table[i] = power as f64;
        i += 1;
    }
    table
};

/// The documented GRIB2 packing tolerance 0.5 * 2^E * 10^-D, for the data
/// representation templates where ecCodes defines no packingError key. Values
/// decode as (R + X * 2^E) * 10^-D with integer X, so rounding X to an integer
/// moves a value by at most half of one quantum. Unlike ecCodes, this omits the
/// reference value's float error, which is far smaller than one quantum.
///
/// No libm: 2^(E-1) is built from its IEEE bits and 10^|D| comes from an exact
/// table, so the result is either exact or one correctly rounded division, and
/// is bit-identical on every IEEE platform. None outside the exact ranges.
pub(crate) fn documented_packing_error(binary_scale: i64, decimal_scale: i64) -> Option<f64> {
    let exponent = binary_scale.checked_sub(1)?;
    if !(-1022..=1023).contains(&exponent) {
        return None;
    }
    let half_quantum = f64::from_bits(((exponent + 1023) as u64) << 52);
    let power = *POW10.get(usize::try_from(decimal_scale.unsigned_abs()).ok()?)?;
    let error = if decimal_scale >= 0 {
        half_quantum / power
    } else {
        half_quantum * power
    };
    (error.is_finite() && error > 0.0).then_some(error)
}

fn check(status: c_int, key: &CStr) -> Result<(), String> {
    if status == 0 {
        Ok(())
    } else {
        Err(format!("ecCodes {} error {status}", key.to_string_lossy()))
    }
}

impl Handle<'_> {
    fn long(&self, key: &CStr) -> Result<i64, String> {
        let mut out = 0;
        check(
            unsafe { (self.api.get_long)(self.ptr.as_ptr(), key.as_ptr(), &mut out) },
            key,
        )?;
        Ok(out as i64)
    }

    pub(crate) fn double(&self, key: &CStr) -> Result<f64, String> {
        let mut out = 0.0;
        check(
            unsafe { (self.api.get_double)(self.ptr.as_ptr(), key.as_ptr(), &mut out) },
            key,
        )?;
        Ok(out)
    }

    /// The maximum absolute packing error in native units. ecCodes defines
    /// packingError for simple, JPEG2000 and PNG packing but not for complex
    /// packing (templates 5.2 and 5.3), which NOAA uses for GFS and HRRR. For
    /// those two templates only, use the documented tolerance.
    pub(crate) fn packing_error(&self) -> Result<f64, String> {
        let key = c"packingError";
        let mut out = 0.0;
        let status = unsafe { (self.api.get_double)(self.ptr.as_ptr(), key.as_ptr(), &mut out) };
        if status != KEY_NOT_FOUND {
            check(status, key)?;
            return Ok(out);
        }
        let template = self.long(c"dataRepresentationTemplateNumber")?;
        if !matches!(template, 2 | 3) {
            return Err(format!(
                "GRIB data representation template 5.{template} has no packing error"
            ));
        }
        documented_packing_error(
            self.long(c"binaryScaleFactor")?,
            self.long(c"decimalScaleFactor")?,
        )
        .ok_or_else(|| "GRIB scale factors are out of range".into())
    }

    fn expect(&self, key: &CStr, expected: i64) -> Result<(), String> {
        let actual = self.long(key)?;
        if actual != expected {
            return Err(format!(
                "GRIB {} = {actual}, expected {expected}",
                key.to_string_lossy()
            ));
        }
        Ok(())
    }

    pub(crate) fn values(&self, expected: usize) -> Result<Vec<f64>, String> {
        let key = c"values";
        let mut n = 0;
        check(
            unsafe { (self.api.get_size)(self.ptr.as_ptr(), key.as_ptr(), &mut n) },
            key,
        )?;
        if n != expected {
            return Err(format!("GRIB2 has {n} values, expected {expected}"));
        }
        let absent = -1.0e100;
        let missing = c"missingValue";
        check(
            unsafe { (self.api.set_double)(self.ptr.as_ptr(), missing.as_ptr(), absent) },
            missing,
        )?;
        let mut values = vec![0.0; n];
        check(
            unsafe {
                (self.api.get_array)(self.ptr.as_ptr(), key.as_ptr(), values.as_mut_ptr(), &mut n)
            },
            key,
        )?;
        if n != values.len() {
            return Err("GFS decoded grid has the wrong length".into());
        }
        for value in &mut values {
            if *value == absent {
                *value = f64::NAN;
            }
        }
        Ok(values)
    }
}

#[cfg(test)]
pub(crate) fn fixture_decoder() -> (Eccodes, [u8; 32]) {
    let path = std::env::var_os("BNGE_TEST_ECCODES_LIB").expect("absolute ecCodes library path");
    let version = std::env::var("BNGE_TEST_ECCODES_API")
        .unwrap()
        .parse()
        .unwrap();
    let sha = std::env::var("BNGE_TEST_ECCODES_SHA256").expect("pinned library SHA-256 in hex");
    assert_eq!(sha.len(), 64);
    assert!(sha.bytes().all(|b| b.is_ascii_hexdigit()));
    let sha = std::array::from_fn(|i| u8::from_str_radix(&sha[i * 2..i * 2 + 2], 16).unwrap());
    // Run the test binary directly in a clean loader environment. Cargo sets LD_LIBRARY_PATH.
    // Preset the exact definitions path so open need not mutate the environment.
    let definitions =
        std::env::var_os("ECCODES_DEFINITION_PATH").expect("absolute definitions path");
    let decoder =
        unsafe { Eccodes::open(Path::new(&path), version, sha, Path::new(&definitions)) }.unwrap();
    (decoder, sha)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn rejects_unpinned_library_before_loading() {
        let fixture =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("src/snowpack_inputs/fixtures/f001.grib2");
        let error = open_pinned_library(&fixture, [0; 32]).unwrap_err();
        assert_eq!(error, "ecCodes library SHA-256 mismatch");
    }

    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    #[test]
    fn fd_loading_survives_path_replacement_and_records_mapped_libraries() {
        let executable = File::open("/proc/self/exe").unwrap();
        let before = mapped_libraries(&executable).unwrap();
        let index = before
            .iter()
            .position(|dependency| dependency.soname.as_deref() == Some("libc.so.6"))
            .unwrap();
        let dependency = &before[index];
        let root = env::temp_dir().join(format!("j2a-eccodes-loader-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let path = root.join("library.so");
        std::os::unix::fs::symlink(&dependency.path, &path).unwrap();
        let file = open_pinned_library(&path, dependency.sha256).unwrap();
        fs::remove_file(&path).unwrap();
        fs::write(&path, b"replacement").unwrap();
        let library = unsafe { Library::new(library_fd_path(&file)) }.unwrap();
        let after = mapped_libraries(&file).unwrap();
        assert_eq!(after[..index], before[..index]);
        assert_eq!(after[index..], before[index + 1..]);
        drop(library);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn documented_packing_error_is_exact_or_one_rounding() {
        // E and D pairs seen in the 2026-12-01 GFS f001 template 5.3 fields.
        for (binary, decimal, expected) in [
            (0, 0, 0.5),       // LAND
            (4, 2, 0.08),      // HGT surface and 0C isotherm
            (0, 2, 0.005),     // TMP, DPT, UGRD, VGRD at 2 m / 10 m
            (0, 1, 0.05),      // TMP surface, RH, TCDC
            (2, 5, 0.00002),   // SNOD
            (2, 7, 0.0000002), // PRATE
            (1, 2, 0.01),      // DSWRF
            (-3, 0, 0.0625),   // exact negative binary scale
            (3, -2, 400.0),    // exact negative decimal scale
            (1, 22, 1.0e-22),
        ] {
            assert_eq!(
                documented_packing_error(binary, decimal).map(f64::to_bits),
                Some(f64::to_bits(expected)),
                "E={binary} D={decimal}"
            );
        }
        assert_eq!(
            documented_packing_error(-1021, 0).map(f64::to_bits),
            Some(f64::MIN_POSITIVE.to_bits())
        );
        assert_eq!(
            documented_packing_error(1024, 0).map(f64::to_bits),
            Some(2046 << 52)
        );
        for (binary, decimal) in [
            (-1022, 0),
            (1025, 0),
            (0, 23),
            (0, -23),
            (1024, -1),
            (i64::MIN, 0),
            (0, i64::MIN),
        ] {
            assert_eq!(
                documented_packing_error(binary, decimal),
                None,
                "E={binary} D={decimal}"
            );
        }
    }

    #[test]
    fn rejects_environment_overrides() {
        let definitions = env::temp_dir().join("definitions");
        let check = |name: &str, value: OsString| {
            check_environment(&definitions, [(name.into(), value)].into_iter())
        };
        assert!(!check_environment(&definitions, std::iter::empty()).unwrap());
        assert!(check(DEFINITION_PATH, definitions.as_os_str().into()).unwrap());
        assert!(check(DEFINITION_PATH, "elsewhere".into()).is_err());
        for name in [
            "ECCODES_EXTRA_DEFINITION_PATH",
            "ECCODES_SAMPLES_PATH",
            "ECCODES_GRIB_JPEG",
            "GRIB_DEFINITION_PATH",
            "GRIBAPI_SAMPLES_PATH",
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "LD_AUDIT",
        ] {
            assert!(check(name, "".into()).is_err());
        }
    }

    #[test]
    fn definitions_hash_covers_sorted_paths_and_contents() {
        let root = env::temp_dir().join(format!("j2a-eccodes-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let sub = root.join("grib2");
        let parameter = sub.join("params.def");
        fs::create_dir(&sub).unwrap();
        fs::write(&parameter, b"parameters\n").unwrap();
        fs::write(root.join("boot.def"), b"definitions\n").unwrap();
        let digest = definitions_sha256(&root).unwrap();
        verify_definitions(&root, digest).unwrap();
        let expected = "7cc8e2bfb261a779dc2683ebf566ee755571bdd51202c355e3bdffe4b8dc2fdc";
        assert_eq!(
            format!("{:x}", sha2::digest::Output::<Sha256>::from(digest)),
            expected
        );
        fs::rename(&parameter, sub.join("other.def")).unwrap();
        assert!(verify_definitions(&root, digest).is_err());
        fs::rename(sub.join("other.def"), &parameter).unwrap();
        fs::write(parameter, b"changed\n").unwrap();
        assert!(verify_definitions(&root, digest).is_err());
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("boot.def", root.join("alias.def")).unwrap();
            assert!(definitions_sha256(&root).is_err());
        }
        fs::remove_dir_all(&root).unwrap();
    }
}
