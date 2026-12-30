//! Build the terrain blocks of one place with a Python worker, through jobs::Owner. Started by
//! tools/native_worker_check.py, which compares the files with the Python server's.
//!
//!   BNGEARTH_JOB_WORKER='["/usr/bin/python3", "/src/launcher.py"]' job_worker REQUEST.json
//!
//! One line of JSON on standard output before and after each block.
use earth_world_host::{
    jobs::{self, Block, Control, Limits, Options, Owner, Settings, Shared},
    world::prepare,
};
use serde_json::{json, Value};
use std::{error::Error, fs, path::PathBuf, time::Duration, time::Instant};

fn main() -> Result<(), Box<dyn Error>> {
    let request = std::env::args()
        .nth(1)
        .ok_or("usage: job_worker REQUEST.json")?;
    let request: Value = serde_json::from_slice(&fs::read(request)?)?;
    let text = |name: &str| request[name].as_str().ok_or(format!("{name} is missing"));
    let number = |v: &Value| v.as_f64().ok_or(format!("{v} is not a number"));
    let mut limits = Limits::default();
    if let Some(seconds) = request["limit_s"].as_f64() {
        limits.job = Duration::from_secs_f64(seconds);
        limits.window = limits.job / 3;
    }
    let shared = Shared::new(Settings {
        program: jobs::program(&std::env::var(jobs::PROGRAM)?)?,
        environment: jobs::environment(std::env::vars_os(), &[]),
        options: Options {
            app: text("app")?.into(),
            user_dir: PathBuf::from(text("user_dir")?),
            cache_dir: PathBuf::from(text("cache_dir")?),
            out_dir: PathBuf::from(text("out_dir")?),
            roads: true,
            grading: true,
            road_widths: true,
            gas_stations: false,
            surface: true,
            sea: false,
            regional_poles: "off".into(),
            bridge_profile: "curve".into(),
            log_level: 30,
            blockcache_mb: 500,
        },
        rotate_mb: None,
        limits,
    });
    let place = json!({"lat": request["lat"], "lon": request["lon"]});
    let plan = prepare::parse(place.as_object().unwrap(), 512., None).map_err(|e| e.to_string())?;
    let size = request["size"].as_u64().ok_or("size is missing")? as usize;
    let never = || false;
    let control = Control {
        cancelled: &never,
        waiting: &never,
        stop: &never,
    };
    let mut owner = Owner::new(shared);
    let survey = owner
        .survey(1, (plan.lat, plan.lon), size, &control)
        .map_err(|e| e.to_string())?;
    println!("{}", json!({"q": survey.q, "hm_zoom": survey.hm_zoom}));
    let mut serials = 0..;
    for spec in request["blocks"].as_array().ok_or("blocks are missing")? {
        let block = Block {
            anchor: 1,
            place: (plan.lat, plan.lon),
            survey,
            center: (number(&spec[0])?, number(&spec[1])?),
            size,
            provisional: spec[2].as_bool().ok_or("provisional is not a flag")?,
            ground_at: (0., 0.),
        };
        println!("{}", json!({ "begin": owner.pid() }));
        let begun = Instant::now();
        let mut serial = || Ok(serials.next().unwrap());
        let mut retry = vec![];
        let built = owner.build(&block, &control, &mut serial, &mut retry);
        let built = built.map_err(|e| format!("{e}; not removed: {retry:?}"))?;
        println!(
            "{}",
            json!({
                "ter": built.ter, "heightmap": built.heightmap, "q": built.q, "zBase": built.z_base,
                "maxHeight": built.max_height, "groundZ": built.ground_z, "complete": built.complete,
                "layers": built.materials.iter().map(|&i| &built.layers[i]).collect::<Vec<_>>(),
                "pid": owner.pid(), "seconds": begun.elapsed().as_secs_f64(),
            })
        );
    }
    Ok(())
}
