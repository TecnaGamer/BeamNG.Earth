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
use std::path::Path;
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
    library_sha256: [u8; 32],
    definitions_sha256: [u8; 32],
    _single_thread: PhantomData<*const ()>,
    _library: Library,
}

impl Eccodes {
    /// # Safety
    /// Use a trusted, immutable CI installation for the library, definitions and
    /// dependencies. Keep the files and paths stable through decoding. The process
    /// must start with an unused ecCodes context. If ECCODES_DEFINITION_PATH is
    /// absent, open sets it for the process lifetime. On Unix the caller must ensure
    /// it is safe to mutate the process environment, by calling in a single-threaded
    /// process before starting any other threads.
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
        let library_sha256 =
            file_sha256(path).map_err(|e| format!("hashing ecCodes library: {e}"))?;
        if library_sha256 != expected_library_sha256 {
            return Err("ecCodes library SHA-256 mismatch".into());
        }
        if !definitions_path.is_absolute()
            || !env::split_paths(definitions_path).eq([definitions_path.to_path_buf()])
        {
            return Err("ecCodes definitions must be one absolute directory".into());
        }
        let configured = check_environment(definitions_path, env::vars_os())?;
        let definitions_sha256 = definitions_sha256(definitions_path)
            .map_err(|e| format!("hashing ecCodes definitions: {e}"))?;
        if !configured {
            // SAFETY: the caller ensures exclusive environment access when configuring ecCodes.
            unsafe { env::set_var(DEFINITION_PATH, definitions_path) };
        }
        let library = unsafe { Library::new(path) }.map_err(|e| format!("loading ecCodes: {e}"))?;
        let version: GetVersion = unsafe { symbol(&library, b"codes_get_api_version\0") }?;
        let actual = unsafe { version() };
        if u64::try_from(actual).ok() != Some(api_version) {
            return Err(format!(
                "ecCodes API version {actual}, expected {api_version}"
            ));
        }
        unsafe {
            Ok(Self {
                new_handle: symbol(&library, b"codes_handle_new_from_message_copy\0")?,
                delete_handle: symbol(&library, b"codes_handle_delete\0")?,
                get_long: symbol(&library, b"codes_get_long\0")?,
                get_double: symbol(&library, b"codes_get_double\0")?,
                set_double: symbol(&library, b"codes_set_double\0")?,
                get_size: symbol(&library, b"codes_get_size\0")?,
                get_array: symbol(&library, b"codes_get_double_array\0")?,
                library_sha256,
                definitions_sha256,
                _single_thread: PhantomData,
                _library: library,
            })
        }
    }

    /// SHA-256 of the library bytes verified before loading, for the manifest sources.
    pub fn library_sha256(&self) -> [u8; 32] {
        self.library_sha256
    }

    /// SHA-256 of the pinned definitions tree, for the manifest sources.
    pub fn definitions_sha256(&self) -> [u8; 32] {
        self.definitions_sha256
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
            let grib = self.message(body)?;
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
            let error = if spec.average {
                grib.double(c"packingError")?
            } else {
                0.0
            };
            if !error.is_finite() || error < 0.0 {
                return Err("invalid GRIB packing error".into());
            }
            Ok(Plane {
                values: grib.values()?,
                start: range.start_hour,
                error,
            })
        })();
        result.map_err(|e: String| format!("{info}: {e}"))
    }

    fn message(&self, body: &[u8]) -> Result<Handle<'_>, String> {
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
            sections = &sections[size..];
        }
        if !sections.is_empty() {
            return Err("multiple GRIB2 fields in one byte range".into());
        }
        // ecCodes copies the message and owns it until Handle is dropped.
        let ptr = unsafe { (self.new_handle)(ptr::null_mut(), body.as_ptr().cast(), body.len()) };
        let ptr = NonNull::new(ptr).ok_or("ecCodes could not parse GRIB2")?;
        Ok(Handle { ptr, api: self })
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
        }
    }
    Ok(configured)
}

fn file_sha256(path: &Path) -> io::Result<[u8; 32]> {
    if !fs::metadata(path)?.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "expected a regular file",
        ));
    }
    let mut file = File::open(path)?;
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
            hash.update(file_sha256(&entry.path())?);
        }
    }
    Ok(())
}

unsafe fn symbol<T: Copy>(library: &Library, name: &[u8]) -> Result<T, String> {
    unsafe { library.get::<T>(name) }
        .map(|symbol| *symbol)
        .map_err(|e| format!("ecCodes symbol: {e}"))
}

struct Handle<'a> {
    ptr: NonNull<c_void>,
    api: &'a Eccodes,
}

impl Drop for Handle<'_> {
    fn drop(&mut self) {
        unsafe { (self.api.delete_handle)(self.ptr.as_ptr()) };
    }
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

    fn double(&self, key: &CStr) -> Result<f64, String> {
        let mut out = 0.0;
        check(
            unsafe { (self.api.get_double)(self.ptr.as_ptr(), key.as_ptr(), &mut out) },
            key,
        )?;
        Ok(out)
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

    fn values(&self) -> Result<Vec<f64>, String> {
        let key = c"values";
        let mut n = 0;
        check(
            unsafe { (self.api.get_size)(self.ptr.as_ptr(), key.as_ptr(), &mut n) },
            key,
        )?;
        if n != NI * NJ {
            return Err(format!("GFS GRIB2 has {n} values, expected {}", NI * NJ));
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
mod tests {
    use super::*;

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn rejects_unpinned_library_before_loading() {
        let fixture =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("src/snowpack_inputs/fixtures/f001.grib2");
        // The hash mismatch must be reported before trying to load this GRIB file.
        let error = unsafe { Eccodes::open(&fixture, 24600, [0; 32], Path::new("")) }
            .err()
            .unwrap();
        assert_eq!(error, "ecCodes library SHA-256 mismatch");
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
        let expected = "7cc8e2bfb261a779dc2683ebf566ee755571bdd51202c355e3bdffe4b8dc2fdc";
        assert_eq!(
            format!("{:x}", sha2::digest::Output::<Sha256>::from(digest)),
            expected
        );
        fs::rename(&parameter, sub.join("other.def")).unwrap();
        assert_ne!(definitions_sha256(&root).unwrap(), digest);
        fs::rename(sub.join("other.def"), &parameter).unwrap();
        fs::write(parameter, b"changed\n").unwrap();
        assert_ne!(definitions_sha256(&root).unwrap(), digest);
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("boot.def", root.join("alias.def")).unwrap();
            assert!(definitions_sha256(&root).is_err());
        }
        fs::remove_dir_all(&root).unwrap();
    }
}
