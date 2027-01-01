//! Cached terrain path for terrain revisions from a pinned,
//! processed DEM. No implicit choice of release, filters or fallback tiles.
mod backend;
mod cells;
#[cfg(feature = "bundled-mod")]
mod direct;
pub(super) mod elevation;
#[cfg(all(feature = "embedded-mod", any(windows, test)))]
mod embedded;
mod files;
#[cfg(feature = "weather-http")]
mod forecast;
mod gone;
mod grant;
#[cfg(any(feature = "weather-http", feature = "elevation-http"))]
mod http;
mod layout;
pub(super) mod manual;
mod ordered;
mod plants;
mod platform;
mod preference;
mod presence;
mod profile;
mod survey;
mod worker;
use backend::{Cached, Host};
use earth_launcher::{player::Performance, server_env::Environment};
use earth_transport::{Options, StartError};
use earth_world::{server_flags::Value, startup::Plan};
use earth_world_host::{
    elevation::{aside::Aside, fetch::ask::ForJobs, mirror},
    jobs::{Shared, Supply},
    map_store::Store,
    world::{first_pool::Pool, pair::Purpose, revision::Session, Description, World},
};
use std::{
    env, fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

fn invalid(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, msg)
}
fn text<'a>(plan: &'a Plan, key: &str) -> io::Result<&'a str> {
    match plan.get(key) {
        Some(Value::Text(v)) => Ok(v),
        _ => Err(invalid(key)),
    }
}
fn integer(plan: &Plan, key: &str) -> io::Result<u32> {
    match plan.get(key) {
        Some(Value::Integer(v)) => u32::try_from(*v).map_err(|_| invalid(key)),
        _ => Err(invalid(key)),
    }
}

fn reserve(profile: &Path) -> io::Result<(String, PathBuf, fs::File)> {
    let top = std::path::absolute(profile)?.join("temp/beamngEarth");
    fs::create_dir_all(&top)?;
    for _ in 0..16 {
        let sid = platform::session_id()?;
        let dir = top.join(&sid);
        match fs::create_dir(&dir) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            result => result?,
        }
        let marker = fs::File::create_new(dir.join(".earthd-session"))?;
        return Ok((sid, dir, marker));
    }
    Err(io::ErrorKind::AlreadyExists.into())
}

pub(super) fn validate(plan: &Plan) -> io::Result<()> {
    validate_mode(plan, false, false).map(|_| ())
}

// Manual sessions always use validate() above. Only a direct --server
// start can opt in. An explicit --offline always takes priority.
fn validate_mode(plan: &Plan, opt_in: bool, surface_opt_in: bool) -> io::Result<bool> {
    let offline = matches!(plan.get("--offline"), Some(Value::Boolean(true)));
    let live =
        cfg!(feature = "weather-http") && opt_in && !offline && text(plan, "--weather")? == "on";
    if (!offline && !live)
        || !matches!(plan.get("--imagery"), Some(Value::Imagery(None)))
        || !(text(plan, "--surface")? == "off"
            || (offline && surface_opt_in && text(plan, "--surface")? == "on"))
        || text(plan, "--airports")? != "off"
        || text(plan, "--near-visual")? != "terrain"
    {
        return Err(invalid("use --offline --imagery off --surface off --airports off --near-visual terrain with a pinned DEM"));
    }
    Ok(live)
}

fn start_error(e: StartError) -> io::Error {
    match e {
        StartError::Address(e) | StartError::Accept(e) | StartError::Watchdog(e) => e,
    }
}

#[cfg(any(feature = "weather-http", test))]
fn wet_roads(live: bool, wet: &str, winter: &str) -> bool {
    let enabled = |name: &str| matches!(name, "on" | "1" | "true" | "real" | "yes");
    live && enabled(wet) && !enabled(winter) && !matches!(winter, "light" | "heavy" | "ice")
}

#[cfg(feature = "snowpack-reader")]
fn pack_path(
    winter: &str,
    raw: &std::ffi::OsStr,
    home: Option<&std::ffi::OsStr>,
) -> Option<PathBuf> {
    if !matches!(winter, "on" | "1" | "true" | "real" | "yes") {
        return None;
    }
    let value = raw
        .to_str()
        .map(str::trim)
        .map(std::ffi::OsStr::new)
        .unwrap_or(raw);
    if let Some(name) = value.to_str() {
        if matches!(
            name.to_ascii_lowercase().as_str(),
            "" | "off" | "1" | "true" | "on"
        ) || name
            .strip_prefix('v')
            .is_some_and(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()))
        {
            return None;
        }
    }
    let path = Path::new(value);
    #[cfg(windows)]
    if let Some(std::path::Component::Prefix(prefix)) = path.components().next() {
        if !matches!(prefix.kind(), std::path::Prefix::Disk(_)) {
            return None;
        }
    }
    if let Ok(child) = path.strip_prefix("~") {
        return Some(Path::new(home?).join(child));
    }
    Some(path.to_owned())
}

#[cfg(feature = "snowpack-reader")]
fn open_pack(
    winter: &str,
    cache: &Path,
    raw: &std::ffi::OsStr,
) -> Option<earth_world_host::pack::Pack> {
    use earth_world_host::pack::{Pack, Session};
    if !matches!(winter, "on" | "1" | "true" | "real" | "yes") {
        return None;
    }
    let now = UNIX_EPOCH.elapsed().unwrap_or_default().as_secs_f64();
    let session =
        env::var_os("BNGE_PAGES_SESSION").and_then(|dir| Session::open(cache, Path::new(&dir)));
    match raw.to_str().map(str::trim) {
        Some("") if !layout::cached_snow(&cache.join("cdn/cdn.json")) => None,
        Some("" | "v1") => {
            let base = env::var_os("BNGE_CDN_BASE")
                .unwrap_or_else(|| "https://tiles.tgforever.net".into());
            Pack::cached_session(cache, base.to_str()?, now, session.as_ref())
        }
        _ => {
            let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" });
            let path = pack_path(winter, raw, home.as_deref())?;
            let pack = Pack::local_session(&path, now, session.as_ref());
            if pack.is_none() {
                eprintln!("No usable local snow pack in BNGE_SNOWPACK");
            }
            pack
        }
    }
}

fn live_winter(live: bool, winter: &str, pack: &str) -> bool {
    live && matches!(winter, "on" | "1" | "true" | "real" | "yes") && pack == "off"
}

fn snow_greeting(winter: &str, snow: &str) -> Option<serde_json::Value> {
    // The legacy "real" alias enables point physics and roads only.
    if winter == "real" {
        return None;
    }
    let mode = if snow.is_empty() { "real" } else { snow };
    let mut info = serde_json::json!({"mode":mode});
    let top = match mode {
        "dusting" => Some((4, 1)),
        "light" => Some((7, 2)),
        "heavy" => Some((8, 4)),
        "deep" => Some((8, 6)),
        "alpine" => Some((8, 5)),
        "spring" => Some((8, 4)),
        _ => None,
    };
    if let Some((cover, depth)) = top {
        info["cover"] = cover.into();
        info["depth"] = depth.into();
    }
    Some(info)
}

fn roads(
    cache: &Path,
    live: bool,
    get: impl Fn(&str) -> Option<std::ffi::OsString>,
) -> io::Result<Option<(String, Store)>> {
    let Some(release) = get("BNGE_ROAD_RELEASE") else {
        return Ok(None);
    };
    if release.is_empty()
        || get("BNGE_L0_ROADS").is_some_and(|v| v == "0")
        || get("BNGE_PROVISIONAL").is_some_and(|v| v == "0")
    {
        return Ok(None);
    }
    if live || get("BNGE_PINNED_DEM").is_none() {
        return Err(invalid(
            "BNGE_ROAD_RELEASE requires --offline with BNGE_PINNED_DEM",
        ));
    }
    let release = release
        .into_string()
        .map_err(|_| invalid("BNGE_ROAD_RELEASE"))?;
    let store = Store::open(&cache.join("mapdata/raw"), &release).map_err(|e| invalid(&e))?;
    Ok(Some((release, store)))
}

/// Decoded elevation for one terrain job. A 2048 m block touches up to 64
/// tiles of 1 MiB, but only about 16 at a time. A job with a much smaller
/// share would read the same tiles again and again.
const JOB_MIB: usize = 48;

/// With little memory use fewer workers, not shares too small for a block.
fn fit_workers(workers: usize, tiles: usize) -> usize {
    (1..=workers)
        .rev()
        .find(|&n| tiles / (n + n.min(2)) >= JOB_MIB)
        .unwrap_or(1)
}

/// Every job gets room for a block, even if a very small budget or the snow's
/// relief tiles leave less. The jobs together can then exceed the budget.
fn job_mib(share: usize) -> usize {
    share.clamp(JOB_MIB, 512)
}

pub(super) fn run(plan: &Plan, performance: &Performance, vars: Environment) -> io::Result<()> {
    let cells_mode = cells::mode(plan, |key| env::var_os(key))?;
    let fetch = elevation::mode(plan, |key| env::var_os(key), cells_mode)?;
    let program = worker::program(plan, |key| env::var_os(key), cells_mode)?;
    let surface = text(plan, "--surface")? == "on" && env::var_os("BNGE_PINNED_DEM").is_some();
    let slopes = surface && env::var("BNGE_SLOPE_ONLY").as_deref() == Ok("1");
    let cover_enabled = surface && env::var("BNGE_WORLDCOVER").as_deref() == Ok("1");
    if slopes && cover_enabled {
        return Err(invalid("choose either BNGE_SLOPE_ONLY or BNGE_WORLDCOVER"));
    }
    let painted = slopes || cover_enabled;
    let by_cells = program.is_some() && cells_mode == elevation::Mode::Download;
    let live = fetch != elevation::Mode::Download
        && !by_cells
        && validate_mode(
            plan,
            env::var_os("BNGE_PINNED_DEM").is_some()
                && env::var("BNGE_LIVE_WEATHER").as_deref() == Ok("1"),
            painted || program.is_some(),
        )?;
    let Some(Value::Path(cache)) = plan.get("--cache-dir") else {
        return Err(invalid("--cache-dir"));
    };
    let modes = [cells_mode, fetch];
    let start = cells::open(cache, modes, |key| env::var_os(key), elevation::connect_to)?;
    for note in &start.notes {
        // Not eprintln: it panics when the log cannot be written.
        let _ = writeln!(io::stderr(), "earthd: {note}");
    }
    let (root, download) = elevation::open(cache, fetch, start.pinned(|key| env::var_os(key)))?;
    let mut for_worker = start.worker(cells_mode);
    if let Some((packs, _)) = &download {
        elevation::for_worker(fetch, packs.release(), &mut for_worker);
    }
    let ahead = start.fetch(cache);
    let supply = ahead.as_ref().filter(|_| program.is_some());
    let supply = supply.map(|downloads| Arc::new(downloads.supply()));
    let roads = roads(cache, live, |k| env::var_os(k))?;
    let Some(Value::Path(profile)) = plan.get("--user-dir") else {
        return Err(invalid("--user-dir"));
    };
    let port = u16::try_from(integer(plan, "--port")?).map_err(|_| invalid("--port"))?;
    let cells = integer(plan, "--cells")?;
    let block = integer(plan, "--block")?;
    let fine = env::var("BNE_DEM_ZOOM")
        .unwrap_or_else(|_| "16".into())
        .parse::<u32>()
        .ok()
        .filter(|v| (10..=16).contains(v))
        .ok_or_else(|| invalid("BNE_DEM_ZOOM"))?;
    let budget = performance
        .memory
        .as_ref()
        .map_err(|e| invalid(e))?
        .resolve(platform::installed_gb(), Default::default())
        .map_err(invalid)?;
    let available = std::thread::available_parallelism().map_or(1, usize::from);
    // At most one job per CPU and a separate, small ground query pool.
    // Divide a single decoded cache budget across all workers.
    let workers = (integer(plan, "--workers")? as usize)
        .clamp(1, 64)
        .min(available)
        .min(usize::from(performance.choices.cores.unwrap_or(64)));
    let (workers, capacity) = match program {
        Some(_) => (1, worker::CAPACITY),
        None => (workers, workers * 2),
    };
    // Keep two owners on a four- or five-thread budget for simultaneous
    // drivers. Prefer three lanes when that still leaves a second owner.
    let lanes = if !cover_enabled {
        1
    } else if matches!(workers, 4 | 5) {
        2
    } else {
        workers.min(3)
    };
    // Each WorldCover worker holds at most eight MiB of decoded cells.
    // Avoid idle worker stacks beyond the session's file admission limit.
    let workers = if cover_enabled {
        (workers / lanes).min(
            (budget.caches.map_mb.max(8) as usize / 8)
                .min(files::PATH_LIMIT / Session::COVER_PATHS),
        )
    } else {
        workers
    };
    // Each active provisional grading job can retain one 8 MiB map
    // batch and (when enabled) one 8 MiB cover sampler. Limit concurrency
    // further by the exact double-precision height grid per worker.
    let workers = if roads.is_some() {
        let grid_mib = (u64::from(block).pow(2)).div_ceil(131072) as usize;
        let mib = 8 + 8 * usize::from(cover_enabled) + grid_mib;
        workers.min((budget.caches.map_mb.max(0) as usize / mib).max(1))
    } else {
        workers
    };
    let mut tiles = budget.caches.dem_tiles.max(0) as usize;
    let window_mib = mirror::terrain::WINDOW_MIB;
    let reuse = program.is_none()
        && roads.is_none()
        && !painted
        && env::var_os("BNGE_TERRAIN_REUSE").is_none_or(|v| v != "0");
    let kept = if reuse { window_mib } else { 0 };
    let workers = fit_workers(workers, tiles.saturating_sub(kept));
    let ground = workers.min(2);
    let mode = |key| {
        env::var(key)
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
    };
    let winter = mode("BNE_WINTER");
    let appearance = !matches!(
        mode("BNE_WINTER_ROADS").as_str(),
        "off" | "0" | "no" | "false"
    );
    let preset = earth_world_host::world::winter::Preset::new(&winter, appearance);
    if painted && preset.is_none() && !matches!(winter.as_str(), "" | "off" | "0" | "false" | "no")
    {
        return Err(invalid(
            "offline surface terrain needs BNE_WINTER=off, light, heavy or ice",
        ));
    }
    #[cfg(feature = "weather-http")]
    let wet = wet_roads(live, &mode("BNE_WET_ROADS"), &winter);
    let hourly = live_winter(live, &winter, &mode("BNGE_SNOWPACK"));
    #[cfg(feature = "snowpack-reader")]
    let pack = open_pack(
        &winter,
        cache,
        env::var_os("BNGE_SNOWPACK").as_deref().unwrap_or_default(),
    );
    #[cfg(feature = "snowpack-reader")]
    let packed = pack.is_some();
    #[cfg(not(feature = "snowpack-reader"))]
    let packed = false;
    let mut extra = std::collections::BTreeMap::new();
    #[cfg(any(feature = "weather-http", feature = "snowpack-reader"))]
    let mut cover = false;
    if hourly || packed || preset.is_some() {
        if let Some(value) = snow_greeting(&winter, &mode("BNE_SNOW")) {
            #[cfg(any(feature = "weather-http", feature = "snowpack-reader"))]
            {
                cover = value["mode"] == "real";
            }
            extra.insert("snow", serde_json::value::to_raw_value(&value)?);
        }
    }
    let reuse = reuse && tiles >= window_mib + 8 * (workers + ground);
    if reuse {
        tiles -= window_mib;
    }
    // Never take the four MiB per worker needed for terrain admission.
    // If the budget is tight, skip relief for cells that do not fit.
    #[cfg(feature = "weather-http")]
    let relief_mib = if hourly && cover {
        let mib = tiles
            .saturating_sub(4 * (workers + ground))
            .min(earth_world_host::weather::relief::Relief::MAX_MIB);
        tiles -= mib;
        mib
    } else {
        0
    };
    // The raw builder beside the Python worker reads as many tiles as any other.
    let rules = program.as_ref().map(|_| worker::raw_first_rules(plan, &vars));
    let rules = rules.transpose()?;
    let beside = usize::from(rules.is_some_and(|r| r.doubles(Purpose::First)));
    let tile_mib = tiles / (workers + beside + ground);
    if tile_mib < 4 {
        return Err(invalid(
            "insufficient decoded elevation budget for this worker count",
        ));
    }
    let tile_mib = job_mib(tile_mib);
    let shutdown = platform::Shutdown::install()?;
    let (sid, dir, marker) = reserve(profile)?;
    let version = include_str!("../../../VERSION").trim();
    let mut attribution = String::from(
        "Elevation: Mapterhorn (https://mapterhorn.com/attribution), AWS Terrain Tiles / Mapzen",
    );
    attribution.push_str(" | ");
    attribution.push_str(earth_world_host::climate::CREDIT);
    let made = |key| Ok::<_, io::Error>(program.is_some() && text(plan, key)? == "on");
    if cover_enabled || made("--surface")? {
        attribution.push_str(" | ");
        attribution.push_str(earth_world_host::cover::CREDIT);
    }
    if live {
        attribution.push_str(" | ");
        attribution.push_str(earth_world_host::weather::derive::CREDIT);
    }
    if roads.is_some() || made("--roads")? || made("--sea")? {
        attribution.push_str(" | © OpenStreetMap contributors, Overture Maps Foundation. ODbL. © OpenStreetMap contributors. Available under the Open Database License. Data from TomTom. https://docs.overturemaps.org/attribution/");
    }
    let info = Description {
        session: sid.clone(),
        version: version.to_owned(),
        app_version: version.to_owned(),
        privacy_region: "neutral".into(),
        release: roads
            .as_ref()
            .map(|(release, _)| release.clone())
            .unwrap_or_default(),
        far_format: text(plan, "--far-format")?.to_owned(),
        near_visual: "terrain".into(),
        attribution,
        format: if cells == 64 { 4 } else { 3 },
        cells,
        block,
        square: f64::from(plan.square),
        available: Default::default(),
        clouds: false,
        sea: false,
        extra,
    };
    let mut session = Session::new(&dir)?;
    if let Some((_, store)) = roads {
        session = session.with_roads(store);
    }
    if painted {
        let fold = !matches!(
            env::var("BNE_LAYER_FOLD")
                .unwrap_or_default()
                .to_ascii_lowercase()
                .as_str(),
            "off" | "0" | "false" | "no"
        );
        session = if cover_enabled {
            session.with_worldcover(cache.to_owned(), fold, lanes)
        } else {
            session.with_slopes(fold)
        };
    }
    if painted && preset.is_some() {
        session = session.with_winter_slot();
    }
    let mut per_job = session.job_paths();
    let (session, mirror) = (Arc::new(session), root.to_owned());
    let by_worker = program.is_some();
    let absolute = std::path::absolute(profile)?;
    let mut pool = if let Some((program, rules)) = program.zip(rules) {
        per_job = Session::MAX_PATHS;
        let paths = [&absolute, cache, &dir].map(PathBuf::as_path);
        let settings = worker::settings(
            program,
            plan,
            performance,
            &budget,
            vars,
            &for_worker,
            paths,
        )?;
        let mut supply: Option<Arc<dyn Supply>> = supply.clone().map(|s| s as _);
        if let Some((packs, _)) = (download.as_ref()).filter(|_| fetch == elevation::Mode::Download)
        {
            supply = Some(Arc::new(ForJobs::new(packs.clone(), supply)));
        }
        let shared = Shared::with_supply(settings, supply);
        let (pool, first) =
            Pool::with_both(session, mirror, tile_mib as u16, shared, capacity, rules)?;
        if !worker::started(&first, || shutdown.requested())? {
            return Ok(());
        }
        pool
    } else {
        Pool::new(session, mirror, tile_mib as u16, workers, capacity)?
    };
    if reuse {
        pool.enable_window();
    }
    if let Some(cells) = &ahead {
        let ahead = cells::Ahead::new(cells.cells.clone(), supply);
        pool.watch(Box::new(
            ahead.and_tags(cells.tags.as_ref().map(|(_, tags)| tags.clone())),
        ));
    }
    let service = Cached {
        winter: preset,
        wet: None,
        gravity: None,
        profile: absolute,
        info,
        pool,
        files: files::Files::start(dir.clone(), marker, per_job)?,
        capacity,
        fine,
        blocked: Default::default(),
        awaiting: Default::default(),
        ignored: Default::default(),
    };
    let mut host = Host::bind(
        port,
        Options::default(),
        World::new(service, Default::default()),
    )
    .map_err(start_error)?;
    host.service().backend.pool.attach(&host)?;
    #[cfg(feature = "snowpack-reader")]
    if let Some(pack) = pack {
        #[cfg(feature = "weather-http")]
        let current = if live {
            Some(Box::new(forecast::provider(cache)?) as earth_world_host::weather::CurrentProvider)
        } else {
            None
        };
        #[cfg(not(feature = "weather-http"))]
        let current = None;
        let sender = host.enable_snowpack(current, pack, appearance, cover)?;
        host.service_mut().backend.wet = Some(sender);
    }
    #[cfg(feature = "weather-http")]
    if live && !packed {
        let current = forecast::provider(cache)?;
        if hourly {
            let pinned = root.clone();
            let mut peaks = earth_world_host::weather::relief::Relief::default();
            let sender = host.enable_weather_and_winter(
                current,
                forecast::winter(cache, appearance)?,
                cover,
                move |cell| {
                    peaks.pinned(
                        &pinned,
                        cell,
                        relief_mib,
                        std::time::SystemTime::UNIX_EPOCH
                            .elapsed()
                            .unwrap_or_default()
                            .as_secs_f64(),
                    )
                },
            )?;
            host.service_mut().backend.wet = Some(sender);
        } else if wet {
            let sender = host.enable_weather_and_roads(current, forecast::roads(cache)?)?;
            host.service_mut().backend.wet = Some(sender);
        } else {
            host.enable_weather(current)?;
        }
    }
    if text(plan, "--gravity")? == "on" {
        let nmax = env::var("BNGE_GRAVITY_NMAX")
            .unwrap_or_else(|_| "2190".into())
            .trim()
            .parse::<usize>()
            .ok()
            .filter(|n| *n > 0)
            .ok_or_else(|| invalid("BNGE_GRAVITY_NMAX"))?
            .min(earth_world::gravity::model::EGM2008_NMAX);
        let gravity = host.gravity_worker(cache.join("gravity"), nmax)?;
        host.service_mut().backend.gravity = Some(gravity);
    }

    let epoch = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_secs_f64();
    let start = Instant::now();
    let (root, aside) = root.aside(ground);
    let threads = ground + aside.as_ref().map_or(0, |_| Aside::WAITING);
    host.enable_ground(
        threads,
        World::ground_anchor,
        move |zoom, lat, lon, cancel| {
            let _place = aside.as_ref().map(|aside| aside.place());
            mirror::points(
                &root,
                zoom,
                lat,
                lon,
                tile_mib,
                epoch + start.elapsed().as_secs_f64(),
                cancel,
            )
            .map_err(|_| "DemUnavailable")
        },
    )?;
    {
        let mut out = io::stdout().lock();
        let mode = if live {
            "LIVE WEATHER via Open-Meteo (0.1 degree cells)"
        } else if by_worker {
            "OFFLINE, terrain blocks by the Python worker"
        } else {
            download.as_ref().map_or("OFFLINE", |(_, mode)| mode)
        };
        writeln!(out,"earthd listening on 127.0.0.1:{} session {sid} -> {} (cached terrain only, cells: {cells}, block: {block}, {mode})",host.port(),dir.display())?;
        out.flush()?;
    }
    let mut swept = Instant::now();
    let mut gone = gone::Gone::default();
    while !shutdown.requested() {
        // Socket reads, drained writes and completed terrain wake this
        // wait. The timeout bounds stop latency on an otherwise idle server.
        host.poll(Duration::from_millis(200));
        if live || packed {
            host.finish_weather();
        }
        backend::finish(&mut host);
        host.report_preparing();
        if swept.elapsed() >= Duration::from_secs(30) {
            swept = Instant::now();
            // This mode tracks only its own session. The file worker
            // refreshes its marker.
            gone.sweep(&mut host, swept, presence::closed);
            host.retire_cached_anchors();
            host.service().backend.pool.expire_window();
        }
    }
    // First: no new download, and no worker that waits for one holds up the exit.
    if let Some((packs, _)) = &download {
        packs.stop();
    }
    if let Some(cells) = ahead {
        cells.stop();
    }
    host.shutdown();
    host.service_mut().backend.pool.shutdown();
    backend::finish(&mut host);
    Ok(())
}

#[cfg(test)]
mod weather_mode_tests {
    use super::*;
    use earth_world::startup::Settings;
    #[test]
    fn small_budgets_reduce_the_workers_and_not_their_shares() {
        // Tiles beside the 14 MiB window with 22, 16, 12, 8 and 4 GB of RAM.
        for (tiles, workers) in [(242, 3), (178, 1), (114, 1), (50, 1), (34, 1)] {
            assert_eq!(fit_workers(3, tiles), workers, "{tiles}");
        }
        assert_eq!(fit_workers(3, 192), 2);
        assert_eq!(fit_workers(64, 242), 3);
        assert_eq!(fit_workers(2, 512), 2);
        assert_eq!([17, 47, 89, 900].map(job_mib), [48, 48, 89, 512]);
    }

    #[test]
    fn road_release_is_explicit_pinned_and_local() {
        let root = std::env::temp_dir().join(format!("earth-launch-roads-{}", std::process::id()));
        let options = |live, release: Option<&str>, pinned: bool, enabled: bool| {
            roads(&root, live, |key| match key {
                "BNGE_ROAD_RELEASE" => release.map(Into::into),
                "BNGE_PINNED_DEM" => pinned.then(|| "dem".into()),
                "BNGE_L0_ROADS" if !enabled => Some("0".into()),
                _ => None,
            })
        };
        assert!(options(false, None, true, true).unwrap().is_none());
        assert!(options(false, Some("test"), false, false)
            .unwrap()
            .is_none());
        assert!(options(false, Some("test"), true, true).is_err());
        fs::create_dir_all(root.join("mapdata/raw/overture-pmtiles/test")).unwrap();
        assert!(options(true, Some("test"), true, true).is_err());
        assert!(options(false, Some("test"), false, true).is_err());
        assert!(options(false, Some("../test"), true, true).is_err());
        assert_eq!(
            options(false, Some("test"), true, true).unwrap().unwrap().0,
            "test"
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    #[cfg(feature = "snowpack-reader")]
    fn local_pack_names_preserve_case_and_reject_remote_versions() {
        use std::ffi::OsStr;
        let path = |w, n: &str| pack_path(w, OsStr::new(n), Some(OsStr::new("Home")));
        for name in ["", " off ", "TRUE", "on", "1", "v1", "v234"] {
            assert_eq!(path("on", name), None);
        }
        for winter in ["off", "light", "heavy", "ice", ""] {
            assert_eq!(path(winter, "Folder"), None);
        }
        assert_eq!(
            path("real", " ~/Snow Pack "),
            Some(Path::new("Home").join("Snow Pack"))
        );
        assert_eq!(path("yes", "Mixed Case"), Some(PathBuf::from("Mixed Case")));
        assert_eq!(path("1", "v1local"), Some(PathBuf::from("v1local")));
    }

    #[test]
    fn winter_requires_an_explicit_pack_opt_out() {
        for name in ["1", "on", "true", "yes", "real"] {
            assert!(live_winter(true, name, "off"));
            for pin in ["", "v1", "on", "/mirror"] {
                assert!(!live_winter(true, name, pin));
            }
            assert!(!live_winter(false, name, "off"));
        }
        for name in ["", "off", "light", "heavy", "ice"] {
            assert!(!live_winter(true, name, "off"));
        }
        assert_eq!(snow_greeting("real", ""), None);
        assert_eq!(
            snow_greeting("on", ""),
            Some(serde_json::json!({"mode":"real"}))
        );
        assert_eq!(
            snow_greeting("1", "none"),
            Some(serde_json::json!({"mode":"none"}))
        );
        assert_eq!(
            snow_greeting("true", "alpine"),
            Some(serde_json::json!({"mode":"alpine","depth":5,"cover":8}))
        );
    }
    #[test]
    fn wet_only_needs_live_and_defers_to_winter() {
        for wet in ["1", "on", "true", "real", "yes"] {
            assert!(wet_roads(true, wet, "off"));
            assert!(!wet_roads(false, wet, ""));
            for winter in ["1", "yes", "on", "true", "real", "heavy", "light", "ice"] {
                assert!(!wet_roads(true, wet, winter));
            }
        }
        for wet in ["", "off", "false", "0", "heavy"] {
            assert!(!wet_roads(true, wet, ""));
        }
    }

    #[test]
    fn slope_preview_requires_both_offline_and_explicit_opt_in() {
        let settings = Settings::read(Path::new("."), None, |_| None);
        let plan = |extra: &str| {
            let args =
                format!("--imagery off --surface on --airports off --near-visual terrain {extra}");
            settings
                .resolve(&args.split_whitespace().map(Into::into).collect::<Vec<_>>())
                .unwrap()
        };
        assert!(validate(&plan("--offline")).is_err());
        assert!(!validate_mode(&plan("--offline"), false, true).unwrap());
        assert!(validate_mode(&plan("--weather on"), true, true).is_err());
    }

    #[test]
    fn offline_wins_and_manual_mode_stays_offline() {
        let settings = Settings::read(Path::new("."), None, |_| None);
        let plan = |extra: &str| {
            let args =
                format!("--imagery off --surface off --airports off --near-visual terrain {extra}");
            settings
                .resolve(&args.split_whitespace().map(Into::into).collect::<Vec<_>>())
                .unwrap()
        };
        for opt in [true, false] {
            assert!(!validate_mode(&plan("--offline --weather on"), opt, false).unwrap());
            assert!(validate_mode(&plan("--weather off"), opt, false).is_err());
        }
        assert!(validate(&plan("--weather on")).is_err());
        assert_eq!(
            validate_mode(&plan("--weather on"), true, false).ok(),
            cfg!(feature = "weather-http").then_some(true)
        );
    }
}
