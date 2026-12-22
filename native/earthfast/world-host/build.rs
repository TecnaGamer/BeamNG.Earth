// Use the same integer kernel as the snow pack builders, without the
// Python and NumPy extension entry points.
fn main() {
    #[cfg(feature = "wet-roads")]
    build_climate();
    println!("cargo:rustc-check-cfg=cfg(snow_standalone)");
    println!("cargo:rustc-cfg=snow_standalone");
}

// Resolve coastal ties with the same rule as the original full grid.
#[cfg(feature = "wet-roads")]
#[allow(dead_code)]
#[path = "../src/climate/core.rs"]
mod climate_source;

#[cfg(feature = "wet-roads")]
fn build_climate() {
    use climate_source::{point, read_grid, HEIGHT, RES, WIDTH};
    use std::{env, fs, path::PathBuf};

    const PNG: &str = "../../../server/koppen_1991_2020_0p1.png";
    println!("cargo:rerun-if-changed={PNG}");
    let grid = read_grid(PNG.as_ref()).expect("valid 1991-2020 Koppen map");
    // Each half row fits in 11 bits. The other five carry the class.
    // Store exclusive ends so one binary search can select a run.
    const HALF: usize = WIDTH / 2;
    let mut offsets = Vec::with_capacity((2 * HEIGHT + 1) * 4);
    let mut runs = Vec::new();
    // Only call the 7x7 coastal search on water close to land. Keep the
    // number of nonzero samples in each column of the current seven rows.
    let mut land = [0u8; WIDTH];
    for bottom in 0..HEIGHT + 3 {
        if bottom < HEIGHT {
            for (n, &v) in land.iter_mut().zip(&grid[bottom * WIDTH..]) {
                *n += u8::from(v != 0);
            }
        }
        if bottom >= 7 {
            for (n, &v) in land.iter_mut().zip(&grid[(bottom - 7) * WIDTH..]) {
                *n -= u8::from(v != 0);
            }
        }
        let Some(y) = bottom.checked_sub(3) else {
            continue;
        };
        let lat = 90. - (y as f64 + 0.5) * RES;
        for left in [0, HALF] {
            offsets.extend_from_slice(&((runs.len() / 2) as u32).to_le_bytes());
            let mut last = 0;
            for i in 0..HALF {
                let x = left + i;
                let mut k = grid[y * WIDTH + x];
                if k == 0 && (!(3..WIDTH - 3).contains(&x) || land[x - 3..x + 4] != [0; 7]) {
                    k = point(&grid, lat, (x as f64 + 0.5) * RES - 180.);
                }
                if i != 0 && k != last {
                    runs.extend_from_slice(&(((i as u16) << 5) | u16::from(last)).to_le_bytes());
                }
                last = k;
            }
            runs.extend_from_slice(&(((HALF as u16) << 5) | u16::from(last)).to_le_bytes());
        }
    }
    offsets.extend_from_slice(&((runs.len() / 2) as u32).to_le_bytes());
    let target = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    fs::write(target.join("koppen-offsets.bin"), offsets).unwrap();
    fs::write(target.join("koppen-runs.bin"), runs).unwrap();
}
