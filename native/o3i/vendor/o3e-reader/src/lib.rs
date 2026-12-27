#![deny(unsafe_code)]
#![deny(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    clippy::arithmetic_side_effects
)]
#[cfg(any(target_endian = "big", target_arch = "x86"))]
compile_error!("Reader requires little endian without x87 return registers");
#[cfg(any(
    target_feature = "fma",
    target_feature = "relaxed-simd",
    target_feature = "simd128"
))]
compile_error!("Reader requires unfused scalar arithmetic");

#[allow(unsafe_code)]
pub mod abi;
pub mod bytes;
pub mod container;
pub mod digest;
pub mod error;
pub mod fmath;
pub mod geo2;
#[cfg(feature = "harness")]
pub mod geo_harness;
pub mod hgrd;
pub mod names;
pub mod pack;
mod streams;
mod out;
pub mod tile;
pub mod facade;
pub mod tables;
pub mod value;
#[cfg(feature = "r25-harness")]
pub mod decode_harness;
