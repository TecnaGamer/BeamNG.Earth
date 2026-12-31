//! Windows worker probes. The process sentinel supplied by the caller is borrowed.
//! Query failures after opening a process are independent for CPU and memory.
const QUERY: u32 = 0x1000;
const VM_READ: u32 = 0x0010;

pub trait Processes {
    fn current(&self) -> usize;
    fn open(&self, access: u32, pid: u32) -> usize;
    fn close(&self, handle: usize);
    fn times(&self, handle: usize) -> Option<[u64; 4]>;
    fn memory(&self, handle: usize) -> Option<(usize, usize)>;
}

struct Owned<'a, P: Processes>(&'a P, usize);
impl<P: Processes> Drop for Owned<'_, P> {
    fn drop(&mut self) {
        self.0.close(self.1);
    }
}
fn acquire<P: Processes>(api: &P, pid: u32, access: u32) -> Option<Owned<'_, P>> {
    let h = api.open(access, pid);
    if h == 0 {
        None
    } else {
        Some(Owned(api, h))
    }
}
pub fn birth<P: Processes>(api: &P, pid: u32, borrowed: Option<usize>) -> Option<u64> {
    let owned;
    let handle = match borrowed {
        Some(0) => return None,
        Some(h) => h,
        None => {
            owned = acquire(api, pid, QUERY)?;
            owned.1
        }
    };
    Some(api.times(handle)?[0])
}
pub fn own<P: Processes>(api: &P) -> Option<(usize, usize)> {
    api.memory(api.current())
}
pub fn mb(bytes: usize) -> f64 {
    bytes as f64 / 1048576.
}
pub fn usage<P: Processes>(api: &P, pid: u32) -> Option<(Option<f64>, Option<f64>)> {
    let h = acquire(api, pid, QUERY | VM_READ)?;
    let cpu = api
        .times(h.1)
        .map(|[_, _, k, u]| (u128::from(k) + u128::from(u)) as f64 / 1e7);
    let mem = api.memory(h.1).map(|(_, private)| mb(private));
    Some((cpu, mem))
}

pub struct Kernel;
impl Processes for Kernel {
    fn current(&self) -> usize {
        unsafe { windows_sys::Win32::System::Threading::GetCurrentProcess() as usize }
    }
    fn open(&self, access: u32, pid: u32) -> usize {
        unsafe { windows_sys::Win32::System::Threading::OpenProcess(access, 0, pid) as usize }
    }
    fn close(&self, h: usize) {
        unsafe {
            windows_sys::Win32::Foundation::CloseHandle(h as _);
        }
    }
    fn times(&self, h: usize) -> Option<[u64; 4]> {
        use windows_sys::Win32::{Foundation::FILETIME, System::Threading::GetProcessTimes};
        let mut times = [FILETIME::default(); 4];
        let [start, end, kernel, user] = &mut times;
        // Each output points to a distinct live FILETIME for the duration of the call.
        if unsafe { GetProcessTimes(h as _, start, end, kernel, user) } == 0 {
            return None;
        }
        Some(times.map(|t| (u64::from(t.dwHighDateTime) << 32) | u64::from(t.dwLowDateTime)))
    }
    fn memory(&self, h: usize) -> Option<(usize, usize)> {
        use windows_sys::Win32::System::ProcessStatus::{
            K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS_EX,
        };
        let size = std::mem::size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32;
        let mut data = PROCESS_MEMORY_COUNTERS_EX {
            cb: size,
            ..Default::default()
        };
        // The extended structure starts with PROCESS_MEMORY_COUNTERS. Pass its full size.
        if unsafe { K32GetProcessMemoryInfo(h as _, (&raw mut data).cast(), size) } == 0 {
            return None;
        }
        Some((data.WorkingSetSize, data.PrivateUsage))
    }
}

#[cfg(test)]
#[test]
fn read_self_and_keep_borrowed_handle() {
    let pid = std::process::id();
    let h = acquire(&Kernel, pid, QUERY).unwrap();
    assert_eq!(birth(&Kernel, pid, Some(h.1)), birth(&Kernel, pid, None));
    assert!(birth(&Kernel, pid, Some(h.1)).is_some());
    assert!(own(&Kernel).unwrap().0 > 0);
    let (cpu, private) = usage(&Kernel, pid).unwrap();
    assert!(cpu.unwrap() >= 0.);
    assert!(private.unwrap() > 0.);
}
