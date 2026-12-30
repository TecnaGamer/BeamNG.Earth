//! What the tests and the fake worker's host mode ask for.
use earth_world_host::jobs::{Block, Limits, Options, Settings, Survey};
use std::{path::Path, time::Duration};

pub const BLOCK: Block = Block {
    anchor: 7,
    place: (46.5, 8.0),
    survey: Survey {
        q: 1. / 128.,
        hm_zoom: 14,
    },
    center: (512., -256.),
    size: 1024,
    provisional: false,
    ground_at: (3., 4.),
};

/// top holds the plan, the user folder with the session s1, and nothing of the system.
pub fn settings(top: &Path, fake: &Path) -> Settings {
    let ms = Duration::from_millis;
    Settings {
        program: [fake, top, Path::new("--job-worker")]
            .map(|p| p.to_str().unwrap().to_owned())
            .to_vec(),
        environment: std::env::vars_os().collect(),
        options: Options {
            app: "1.2.3".into(),
            user_dir: top.join("game"),
            cache_dir: top.join("cache"),
            out_dir: top.join("game/temp/beamngEarth/s1"),
            roads: false,
            grading: true,
            road_widths: true,
            gas_stations: true,
            surface: true,
            sea: false,
            regional_poles: "off".into(),
            bridge_profile: "curve".into(),
            log_level: 30,
            blockcache_mb: 500,
        },
        rotate_mb: Some(1000.),
        limits: Limits {
            start: ms(20_000),
            job: ms(20_000),
            window: ms(300),
            repeat: ms(60_000),
            grace: ms(300),
            pause: ms(50),
            rest: ms(800),
            bye: ms(5_000),
            gone: ms(5_000),
        },
    }
}
