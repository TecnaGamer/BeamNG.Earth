//! The packaged program for Windows is a loader that starts the real Python: ending the loader
//! would leave a hung Python behind. A job object of its own holds both. The host never enters one,
//! so that no other child of it, such as the game, ends with it.
use std::{
    ffi::c_void,
    io,
    mem::size_of,
    os::windows::{
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
        process::CommandExt,
    },
    process::{Child, Command},
    ptr::null,
};

#[link(name = "kernel32")]
unsafe extern "system" {
    fn CreateJobObjectW(security: *const c_void, name: *const u16) -> *mut c_void;
    fn SetInformationJobObject(job: *mut c_void, class: i32, info: *const c_void, size: u32)
        -> i32;
    fn QueryInformationJobObject(
        job: *mut c_void,
        class: i32,
        info: *mut c_void,
        size: u32,
        used: *mut u32,
    ) -> i32;
    fn AssignProcessToJobObject(job: *mut c_void, process: *mut c_void) -> i32;
    fn TerminateJobObject(job: *mut c_void, code: u32) -> i32;
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut c_void;
    fn TerminateProcess(process: *mut c_void, code: u32) -> i32;
    fn WaitForSingleObject(handle: *mut c_void, ms: u32) -> u32;
}

#[repr(C)]
#[derive(Default)]
struct BasicLimits {
    process_time: i64,
    job_time: i64,
    flags: u32,
    working_set: [usize; 2],
    processes: u32,
    affinity: usize,
    priority: u32,
    scheduling: u32,
}

/// JOBOBJECT_EXTENDED_LIMIT_INFORMATION
#[repr(C)]
#[derive(Default)]
struct Limits {
    basic: BasicLimits,
    io: [u64; 6],
    memory: [usize; 4],
}
const LIMITS: i32 = 9;
const KILL_ON_JOB_CLOSE: u32 = 0x2000;

/// JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
#[repr(C)]
#[derive(Default)]
struct Accounting {
    times: [i64; 4],
    faults: u32,
    total: u32,
    active: u32,
    ended: u32,
}
const ACCOUNTING: i32 = 1;

pub fn prepare(command: &mut Command) {
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

pub struct Group {
    /// Not inheritable: the worker ends with the host, whose handle is the only one.
    job: Option<OwnedHandle>,
    /// The Python that said hello. The handle keeps its number from being used again.
    python: Option<OwnedHandle>,
}

fn job_for(child: &Child) -> io::Result<OwnedHandle> {
    // SAFETY: null security and name make a private object. The handle is checked before it is owned.
    let job = unsafe {
        let handle = CreateJobObjectW(null(), null());
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        OwnedHandle::from_raw_handle(handle)
    };
    let mut limits = Limits::default();
    limits.basic.flags = KILL_ON_JOB_CLOSE;
    // SAFETY: both handles are open, and the structure has the documented layout and size.
    let done = unsafe {
        let info = (&raw const limits).cast();
        SetInformationJobObject(
            job.as_raw_handle(),
            LIMITS,
            info,
            size_of::<Limits>() as u32,
        ) != 0
            && AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) != 0
    };
    if done {
        Ok(job)
    } else {
        Err(io::Error::last_os_error())
    }
}

impl Group {
    pub fn new(child: &Child) -> Self {
        let job = job_for(child)
            .inspect_err(|e| super::process::say(&format!("no job object, ended by its id: {e}")))
            .ok();
        Self { job, python: None }
    }

    pub fn attach(&mut self, child: &Child, pid: u32) -> Result<(), String> {
        const TERMINATE_AND_WAIT: u32 = 0x10_0001;
        if pid == child.id() {
            return Ok(());
        }
        // SAFETY: the handle is checked before it is owned.
        let handle = unsafe { OpenProcess(TERMINATE_AND_WAIT, 0, pid) };
        if handle.is_null() {
            return Err(format!("process {pid}: {}", io::Error::last_os_error()));
        }
        // SAFETY: as above.
        self.python = Some(unsafe { OwnedHandle::from_raw_handle(handle) });
        Ok(())
    }

    /// The child itself is ended by the caller.
    pub fn terminate(&self) {
        // SAFETY: open handles of our own. Ended processes only return an error.
        unsafe {
            if let Some(job) = &self.job {
                TerminateJobObject(job.as_raw_handle(), 1);
            }
            if let Some(python) = &self.python {
                TerminateProcess(python.as_raw_handle(), 1);
            }
        }
    }

    /// The end of the stream does not show this: the loader keeps its own copies of both pipes.
    pub fn gone(&self) -> bool {
        let empty = self.job.as_ref().is_none_or(|job| {
            let mut now = Accounting::default();
            // SAFETY: an open handle, and a structure of the documented layout and size.
            let done = unsafe {
                let info = (&raw mut now).cast();
                let size = size_of::<Accounting>() as u32;
                QueryInformationJobObject(
                    job.as_raw_handle(),
                    ACCOUNTING,
                    info,
                    size,
                    null::<u32>().cast_mut(),
                )
            };
            done == 0 || now.active == 0
        });
        // SAFETY: an open handle with the right to wait.
        let ended = |p: &OwnedHandle| unsafe { WaitForSingleObject(p.as_raw_handle(), 0) } == 0;
        empty && self.python.as_ref().is_none_or(ended)
    }
}

#[cfg(all(test, target_pointer_width = "64"))]
mod tests {
    use super::*;

    #[test]
    fn structures_have_the_sizes_the_system_expects() {
        assert_eq!((size_of::<Limits>(), size_of::<Accounting>()), (144, 48));
    }
}
