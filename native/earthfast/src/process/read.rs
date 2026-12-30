//! Process reads. Only the four fixed procfs leaves below can be opened.
//! A read can fail between enumerating a child and opening its file.
use super::linux::{self, Error, Proportional};

pub trait Source {
    fn bytes(&self, path: &str) -> Option<Vec<u8>>;
    fn text(&self, path: &str) -> Option<String> {
        String::from_utf8(self.bytes(path)?).ok()
    }
    fn page_size(&self) -> Option<u64>;
}
pub struct Proc;
#[cfg(not(target_os = "linux"))]
impl Source for Proc {
    fn bytes(&self, _: &str) -> Option<Vec<u8>> {
        None
    }
    fn page_size(&self) -> Option<u64> {
        None
    }
}
#[cfg(target_os = "linux")]
impl Source for Proc {
    fn bytes(&self, path: &str) -> Option<Vec<u8>> {
        std::fs::read(path).ok()
    }
    fn page_size(&self) -> Option<u64> {
        // _SC_PAGESIZE has no arguments beyond its selector.
        let n = unsafe { libc::sysconf(libc::_SC_PAGESIZE) };
        (n > 0).then_some(n as u64)
    }
}
pub fn own(s: &impl Source, private: bool) -> Result<(f64, f64), Error> {
    let text = s.text("/proc/self/status").ok_or(Error::Invalid)?;
    Ok(linux::status(&text, private)?.parts())
}
pub fn resident(s: &impl Source) -> Result<f64, Error> {
    let text = s.text("/proc/self/statm").ok_or(Error::Invalid)?;
    linux::statm(&text, || s.page_size())
}
pub fn pool(s: &impl Source, pid: u32) -> Result<f64, Error> {
    let text = s
        .text(&format!("/proc/{pid}/status"))
        .ok_or(Error::Invalid)?;
    linux::status(&text, false)?.total().ok_or(Error::Invalid)
}
pub fn birth(s: &impl Source, pid: u32) -> Option<u64> {
    linux::birth(&s.bytes(&format!("/proc/{pid}/stat"))?)
}
fn pss(s: &impl Source, pid: u32, mode: Proportional) -> Option<linux::Kb> {
    linux::proportional(&s.text(&format!("/proc/{pid}/smaps_rollup"))?, mode)
}
pub fn report(s: &impl Source, pid: u32) -> Option<f64> {
    pss(s, pid, Proportional::Report)?.total()
}
pub fn parts(s: &impl Source, pid: u32) -> Option<(f64, f64)> {
    Some(pss(s, pid, Proportional::Watchdog)?.parts())
}
#[cfg(all(test, target_os = "linux"))]
#[test]
fn current_and_departed() {
    let pid = std::process::id();
    assert!(resident(&Proc).unwrap() > 0.);
    assert!(own(&Proc, false).unwrap().0 > 0.);
    assert!(pool(&Proc, pid).unwrap() > 0.);
    assert!(birth(&Proc, pid).unwrap() > 0);
    assert!(report(&Proc, pid).unwrap() > 0.);
    assert!(parts(&Proc, pid).unwrap().0 > 0.);

    let mut child = std::process::Command::new("/bin/cat")
        .stdin(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    let id = child.id();
    let start = birth(&Proc, id);
    let child_size = pool(&Proc, id);
    assert!(child.wait().unwrap().success());
    assert!(start.is_some() && child_size.is_ok());
    assert_eq!(birth(&Proc, id), None);
    assert_eq!(pool(&Proc, id), Err(Error::Invalid));
    assert_eq!(parts(&Proc, id), None);
}
