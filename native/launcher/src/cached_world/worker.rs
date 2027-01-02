//! The developer option BNGEARTH_JOB_WORKER: the Python worker builds all terrain blocks of the
//! session, first and follow, graded. If one is late, the game first gets a raw block (the world host's `beside`).
use super::{elevation::Mode, invalid, text, validate_mode};
use earth_launcher::{player::Performance, server_env::Environment};
use earth_world::{cpu_split, membudget::startup::Budget, server_flags::Value, startup::Plan};
use earth_world_host::{
    jobs::{self, Fault, Options, Settings, PROGRAM},
    world::pair::Rules,
};
use std::{
    ffi::OsStr,
    io,
    path::Path,
    sync::mpsc::{Receiver, RecvTimeoutError},
    time::Duration,
};

/// Jobs of all players, queued, running and not collected. One player has at most three.
pub(super) const CAPACITY: usize = 8;

/// The worker's program, None without the option. A program that is not there or an option that the
/// worker cannot serve ends the start: never go on with other terrain than asked for.
pub(super) fn program(
    plan: &Plan,
    get: impl Fn(&str) -> Option<std::ffi::OsString>,
    cells: Mode,
) -> io::Result<Option<Vec<String>>> {
    let Some(value) = get(PROGRAM) else {
        return Ok(None);
    };
    for name in ["BNGE_SLOPE_ONLY", "BNGE_WORLDCOVER", "BNGE_ROAD_RELEASE"] {
        if get(name).is_some_and(|v| !v.is_empty() && v != "0") {
            return Err(invalid(&format!("choose either {name} or {PROGRAM}")));
        }
    }
    if !fits(plan, cells == Mode::Download)? || plan.square != 1 {
        return Err(invalid(&format!(
            "{PROGRAM} needs --offline (or BNGEARTH_FETCH_CELLS=1 and --weather off) --imagery off --airports off --near-visual terrain and a one-metre grid"
        )));
    }
    let value = value.to_str().ok_or_else(|| invalid(PROGRAM))?;
    jobs::program(value).map(Some).map_err(|e| invalid(&e))
}

/// This server fetches the map cells for the worker: then it needs no --offline. Without
/// BNGEARTH_FETCH_ELEVATION its elevation must be on disk. The worker itself never uses the network.
fn fits(plan: &Plan, cells: bool) -> io::Result<bool> {
    let quiet = matches!(plan.get("--imagery"), Some(Value::Imagery(None)))
        && text(plan, "--weather")? == "off"
        && text(plan, "--airports")? == "off"
        && text(plan, "--near-visual")? == "terrain";
    Ok(validate_mode(plan, false, true).is_ok() || (cells && quiet))
}

/// When the game gets a raw block first: the Python server's settings for its provisional ones.
pub(super) fn raw_first_rules(plan: &Plan, vars: &Environment) -> io::Result<Rules> {
    let get = |name| vars.get(OsStr::new(name)).map(|v| v.to_string_lossy());
    let follow = "BNGE_PROVISIONAL_FOLLOW_S";
    let grading = text(plan, "--grading")? == "on";
    Rules::new(
        grading,
        get("BNGE_PROVISIONAL").as_deref(),
        get(follow).as_deref(),
    )
    .ok_or_else(|| invalid(&format!("{follow} is not a number")))
}

/// Threads of one call of a native kernel in the worker. The Python server is pinned to its share of
/// the CPUs and its workers with it. This server pins nothing, so the worker gets the number.
fn threads(available: usize, small_machine: bool, cores: usize) -> usize {
    let share = if small_machine { 0.5 } else { 0.25 };
    cpu_split::target(available, share, cores).unwrap_or(1)
}

/// The block cache's part of the download cache's limit, as blockcache.budget_mb has it.
fn blockcache_mb(cap_gb: Option<f64>) -> u32 {
    let share = |gb: f64| (gb * 100.).clamp(500., 4000.).round_ties_even() as u32;
    cap_gb.filter(|&gb| gb > 0.).map_or(2000, share)
}

/// vars: this server's environment with the player's saved choices in it.
pub(super) fn settings(
    program: Vec<String>,
    plan: &Plan,
    performance: &Performance,
    budget: &Budget,
    vars: Environment,
    cells: &[(&str, String)],
    [user_dir, cache_dir, out_dir]: [&Path; 3],
) -> io::Result<Settings> {
    let on = |key| Ok::<_, io::Error>(text(plan, key)? == "on");
    let verbose = matches!(plan.get("--verbose"), Some(Value::Boolean(true)));
    let cores = vars.get(OsStr::new("BNGE_SERVER_CORES"));
    let cores = cores.and_then(|v| v.to_str()?.trim().parse().ok());
    let available = std::thread::available_parallelism().map_or(1, usize::from);
    let threads = threads(available, budget.small_machine, cores.unwrap_or(0));
    let choices = [("BNGE_NATIVE_THREADS", threads.to_string())];
    // Not with --pin off, as in the Python server.
    let choices = &choices[..usize::from(performance.placement.is_some())];
    let mut environment = jobs::environment(vars, choices);
    jobs::replace(&mut environment, cells);
    Ok(Settings {
        program,
        environment,
        options: Options {
            app: include_str!("../../../../VERSION").trim().to_owned(),
            user_dir: user_dir.to_owned(),
            cache_dir: std::path::absolute(cache_dir)?,
            out_dir: out_dir.to_owned(),
            roads: on("--roads")?,
            grading: on("--grading")?,
            road_widths: on("--road-widths")?,
            gas_stations: on("--gas-stations")?,
            surface: on("--surface")?,
            sea: on("--sea")?,
            regional_poles: text(plan, "--regional-poles")?.to_owned(),
            bridge_profile: text(plan, "--bridge-profile")?.to_owned(),
            log_level: if verbose { 10 } else { 20 },
            blockcache_mb: blockcache_mb(match plan.get("--cache-cap") {
                Some(Value::Number(gb)) => Some(*gb),
                _ => None,
            }),
        },
        // budget.ROTATE_MB, the Python server's limit for its block workers, by the same RAM tiers.
        rotate_mb: (budget.rotate_mb > 0).then_some(budget.rotate_mb as f64),
        limits: Default::default(),
    })
}

/// Before the server listens: a program that is no worker is an error of the start. False: stopped.
pub(super) fn started(
    first: &Receiver<Result<(), Fault>>,
    stopped: impl Fn() -> bool,
) -> io::Result<bool> {
    loop {
        match first.recv_timeout(Duration::from_millis(100)) {
            Ok(Ok(())) => return Ok(true),
            Ok(Err(e)) if !stopped() => return Err(io::Error::other(format!("{PROGRAM}: {e}"))),
            Err(RecvTimeoutError::Disconnected) if !stopped() => {
                return Err(io::Error::other(PROGRAM))
            }
            _ if stopped() => return Ok(false),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_for_the_worker_follow_the_python_server() {
        // (CPUs, less than 20 GB of RAM, the player's cores) -> cpupin's share, at most half.
        for (args, want) in [
            ((8, true, 0), 4),
            ((16, false, 0), 4),
            ((16, false, 2), 2),
            ((4, false, 6), 2),
            ((1, true, 0), 1),
        ] {
            assert_eq!(threads(args.0, args.1, args.2), want, "{args:?}");
        }
        for (cap, want) in [
            (None, 2000),
            (Some(0.), 2000),
            (Some(1.), 500),
            (Some(20.), 2000),
            (Some(30.5), 3050),
            (Some(900.), 4000),
        ] {
            assert_eq!(blockcache_mb(cap), want, "{cap:?}");
        }
    }
}
