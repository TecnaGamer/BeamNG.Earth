//! Linux physical core IDs. A single observation serves both strict detection
//! and the more permissive grouping used on a single class of cores.
pub type Id<T> = (Option<i32>, Option<T>);
pub type Keys<T> = (Option<(i32, i32)>, Option<(T, T)>);

/// The kernel prints "%d\n". Minus one is an explicit unknown value,
/// distinct from a truncated file or a noncanonical decimal.
pub fn kernel_id(text: &str) -> Option<i32> {
    let digits = text.strip_suffix('\n')?;
    match digits {
        "-1" => Some(-1),
        "0" => Some(0),
        _ if digits.len() <= 10
            && !digits.starts_with('0')
            && digits.as_bytes().iter().all(u8::is_ascii_digit) =>
        {
            digits.parse().ok()
        }
        _ => None,
    }
}

/// A read error stops this CPU's observation. A successful read of malformed
/// text must still allow the other file to be read. Preserve package-first keys.
pub fn core_keys<T, E>(
    cpu: i64,
    mut read: impl FnMut(&str) -> Result<Id<T>, E>,
) -> Result<Keys<T>, E> {
    let base = format!("/sys/devices/system/cpu/cpu{cpu}/topology");
    let core = read(&format!("{base}/core_id"))?;
    let package = read(&format!("{base}/physical_package_id"))?;
    Ok((package.0.zip(core.0), package.1.zip(core.1)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_complete_kernel_lines_are_strict() {
        for (s, n) in [("-1\n", -1), ("0\n", 0), ("2147483647\n", i32::MAX)] {
            assert_eq!(kernel_id(s), Some(n));
        }
        for s in [
            "",
            "\n",
            "-2\n",
            "-0\n",
            "2",
            "02\n",
            "1\r\n",
            "+4\n",
            "١\n",
            "2147483648\n",
            "1\n\n",
            "1_0\n",
            " 1\n",
        ] {
            assert_eq!(kernel_id(s), None);
        }
    }
    #[test]
    fn one_read_gives_both_keys() {
        let mut paths = Vec::new();
        let result = core_keys(3, |path| {
            paths.push(path.to_string());
            let s = if path.ends_with("core_id") {
                "2"
            } else {
                "1\n"
            };
            Ok::<_, ()>((kernel_id(s), s.trim().parse::<i64>().ok()))
        });
        assert_eq!(
            paths,
            [
                "/sys/devices/system/cpu/cpu3/topology/core_id",
                "/sys/devices/system/cpu/cpu3/topology/physical_package_id"
            ]
        );
        assert_eq!(result, Ok((None, Some((1, 2)))));
        let mut calls = 0;
        let failed = core_keys::<i64, _>(0, |_| {
            calls += 1;
            Err(())
        });
        assert!(failed.is_err());
        assert_eq!(calls, 1);
    }
}
