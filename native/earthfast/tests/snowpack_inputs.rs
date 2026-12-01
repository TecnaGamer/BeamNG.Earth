//! Offline fixture harness. Run cargo test --features snowpack-eccodes
//! --test snowpack_inputs -- snowpack_inputs:: to exercise the adapters.
#![allow(dead_code, unused_imports)]

#[path = "../src/dm.rs"]
mod dm;
#[path = "../src/par.rs"]
mod par;
#[path = "../src/snow.rs"]
mod snow;
#[path = "../src/snowfield.rs"]
mod snowfield;
#[path = "../src/snowobs.rs"]
mod snowobs;
#[path = "../src/snowpack.rs"]
mod snowpack;
#[path = "../src/roadstate.rs"]
mod roadstate;
#[path = "../src/snowroad.rs"]
mod snowroad;
#[path = "../src/snowpack_inputs.rs"]
mod snowpack_inputs;

#[cfg(feature = "cloudmodel")]
#[path = "../src/cloudmodel/mod.rs"]
mod cloudmodel;
