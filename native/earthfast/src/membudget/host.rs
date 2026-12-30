//! Read memory as seen by the machine and by the server's cgroup.
//! Limits are in decimal GB, unlike process accounting and zram inputs.
mod os;
pub(crate) mod py;
const ROOT: &str = "/sys/fs/cgroup";

trait System {
    fn read(&self, path: &str) -> Option<String>;
    fn pages(&self) -> Option<(i64, i64)>;
    fn zram(&self) -> Vec<String>;
    fn windows(&self) -> Option<(u64, u64)>;
}

fn membership(os: &impl System) -> String {
    os.read("/proc/self/cgroup")
        .and_then(|s| {
            s.lines().rev().find_map(|line| {
                line.strip_prefix("0::")
                    .map(|name| format!("{ROOT}{}", name.trim()))
            })
        })
        .unwrap_or_default()
}

fn bytes(s: &str) -> Option<i128> {
    s.trim().parse().ok()
}

// The kernel normally emits both words. An absent second word raises an
// IndexError on the direct cgroup API, unlike a malformed numeric value.
#[derive(Debug)]
struct MissingWord;

fn scope(
    os: &impl System,
    mut dir: &str,
    root: &str,
    free: bool,
) -> Result<Option<f64>, MissingWord> {
    let mut best: Option<f64> = None;
    while dir.starts_with(root) && dir.len() > root.len() {
        let leaf = |name: &str| os.read(std::path::Path::new(dir).join(name).to_str()?);
        if let Some(maximum) = leaf("memory.max").filter(|s| s.trim() != "max") {
            let remaining = if free {
                if let Some(current) = leaf("memory.current").and_then(|v| bytes(&v)) {
                    let mut inactive = 0;
                    if let Some(stats) = leaf("memory.stat") {
                        if let Some(field) = stats.lines().find(|s| s.starts_with("inactive_file "))
                        {
                            inactive =
                                bytes(field.split_ascii_whitespace().nth(1).ok_or(MissingWord)?)
                                    .unwrap_or(0);
                        }
                    }
                    bytes(&maximum)
                        .and_then(|n| n.checked_sub(current)?.checked_add(inactive))
                        .map(|n| n.max(0))
                } else {
                    None
                }
            } else {
                bytes(&maximum)
            };
            if let Some(n) = remaining {
                let gb = n as f64 / 1e9;
                best = Some(best.map_or(gb, |v| v.min(gb)));
            }
        }
        // Membership "/" includes the root once. Keep a trailing slash for
        // this iteration and strip it when ascending, like os.path.dirname.
        let Some((parent, _)) = dir.rsplit_once(std::path::is_separator) else {
            break;
        };
        dir = parent.trim_end_matches(std::path::is_separator);
    }
    Ok(best)
}

fn physical<E>(
    os: &impl System,
    limit: impl FnOnce() -> Result<Option<f64>, E>,
) -> Result<Option<f64>, E> {
    if let Some((size, pages)) = os.pages() {
        let gb = (i128::from(size) * i128::from(pages)) as f64 / 1e9;
        // An explicit zero total cap is ignored, unlike zero available room.
        return Ok(Some(match limit()? {
            Some(value) if value != 0. && value < gb => value,
            _ => gb,
        }));
    }
    Ok(os.windows().map(|(total, _)| total as f64 / 1e9))
}

fn available<E>(
    os: &impl System,
    limit: impl FnOnce() -> Result<Option<f64>, E>,
) -> Result<Option<f64>, E> {
    let available = os.read("/proc/meminfo").and_then(|s| {
        let field = s.lines().find(|s| s.starts_with("MemAvailable:"))?;
        bytes(field.split_ascii_whitespace().nth(1)?)?.checked_mul(1024)
    });
    if let Some(n) = available {
        let gb = n as f64 / 1e9;
        return Ok(Some(limit()?.map_or(gb, |value| gb.min(value))));
    }
    Ok(os.windows().map(|(_, free)| free as f64 / 1e9))
}

// A sample failing at any point counts swap at full weight.
fn swap_inputs(os: &impl System) -> Option<(f64, f64, f64)> {
    let mut used = 0_i128;
    for line in os.read("/proc/swaps")?.lines().skip(1) {
        if let Some(n) = line.split_ascii_whitespace().nth(3) {
            used = used.checked_add(bytes(n)?)?;
        }
    }
    let (mut orig, mut ram) = (0_i128, 0_i128);
    if used > 0 {
        for path in os.zram() {
            let line = os.read(&path)?;
            let mut words = line.split_ascii_whitespace();
            if let (Some(o), Some(_), Some(r)) = (words.next(), words.next(), words.next()) {
                orig = orig.checked_add(bytes(o)?)?;
                ram = ram.checked_add(bytes(r)?)?;
            }
        }
    }
    Some((
        used as f64 / 1024.,
        orig as f64 / 1048576.,
        ram as f64 / 1048576.,
    ))
}

fn weight(os: &impl System, now: f64, previous: Option<f64>, at: f64, interval: f64) -> (f64, f64) {
    if let Some(w) = previous {
        if now - at < interval {
            return (w, at);
        }
    }
    let w = swap_inputs(os).map_or(1., |(used, orig, ram)| {
        super::ram_swap_weight(used, orig, ram)
    });
    (w, now)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Capped;
    impl System for Capped {
        fn read(&self, path: &str) -> Option<String> {
            let path = path.replace('\\', "/");
            let value = match path.as_str() {
                "/proc/self/cgroup" => "1:ignored:/other\n0::/worker/job\n",
                "/proc/meminfo" => "MemAvailable: 4096000 kB\n",
                "/sys/fs/cgroup/worker/job/memory.max" => "1500000000",
                "/sys/fs/cgroup/worker/job/memory.current" => "1400000000",
                "/sys/fs/cgroup/worker/job/memory.stat" => "inactive_file 100000000",
                "/sys/fs/cgroup/worker/memory.max" => "4000000000",
                "/sys/fs/cgroup/worker/memory.current" => "3900000000",
                "/proc/swaps" => "header\n/dev/zram0 partition 2048 1024 1\n/s file 2048 1024 0\n",
                "/sys/block/zram0/mm_stat" => "1048576 0 524288",
                _ => return None,
            };
            Some(value.into())
        }
        fn pages(&self) -> Option<(i64, i64)> {
            Some((4096, 4_000_000))
        }
        fn windows(&self) -> Option<(u64, u64)> {
            panic!("unexpected fallback")
        }
        fn zram(&self) -> Vec<String> {
            vec!["/sys/block/zram0/mm_stat".into()]
        }
    }

    #[test]
    fn parent_can_be_tighter_only_for_available() {
        let dir = membership(&Capped);
        assert_eq!(dir, "/sys/fs/cgroup/worker/job");
        assert_eq!(
            physical(&Capped, || scope(&Capped, &dir, ROOT, false)).unwrap(),
            Some(1.5)
        );
        assert_eq!(
            available(&Capped, || scope(&Capped, &dir, ROOT, true)).unwrap(),
            Some(0.1)
        );
        assert_eq!(
            available(&Capped, || Ok::<_, ()>(Some(0.))).unwrap(),
            Some(0.)
        );
    }

    #[test]
    fn cache_expires_at_the_interval() {
        assert_eq!(weight(&Capped, 40., Some(0.5), 30.001, 10.), (0.5, 30.001));
        assert_eq!(weight(&Capped, 40., Some(0.5), 30., 10.), (0.75, 40.));
    }
}
