//! Native decoder loaded only by the offline builder. Pin the CI package and its
//! definitions and pass its exact API version, e.g. 24600 for ecCodes 2.46.0.
use super::gfs::{GfsRange, Plane, NI, NJ};
use libloading::Library;
use std::ffi::{c_char, c_double, c_int, c_long, c_void, CStr};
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

pub struct Eccodes {
    new_handle: NewHandle,
    delete_handle: DeleteHandle,
    get_long: GetLong,
    get_double: GetDouble,
    set_double: SetDouble,
    get_size: GetSize,
    get_array: GetArray,
    _library: Library,
}

impl Eccodes {
    /// # Safety
    /// The path must name a trusted ecCodes library with its matching definitions and
    /// dependencies installed by the builder environment. A library can execute on load.
    pub unsafe fn open(path: &Path, api_version: u64) -> Result<Eccodes, String> {
        if !path.is_absolute() {
            return Err("ecCodes library path must be absolute".into());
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
                _library: library,
            })
        }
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
            } else if !value.is_finite() {
                return Err("non-finite GRIB2 value".into());
            }
        }
        Ok(values)
    }
}
