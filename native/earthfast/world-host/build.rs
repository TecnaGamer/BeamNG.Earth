// Use the same integer kernel as the snow pack builders, without the
// Python and NumPy extension entry points.
fn main() {
    println!("cargo:rustc-check-cfg=cfg(snow_standalone)");
    println!("cargo:rustc-cfg=snow_standalone");
}
