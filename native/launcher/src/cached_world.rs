//! Explicit offline path for terrain revisions from a pinned,
//! processed DEM. No implicit choice of release, filters or fallback tiles.
mod backend;
#[cfg(feature = "bundled-mod")]
mod direct;
#[cfg(all(feature = "embedded-mod", any(windows, test)))]
mod embedded;
mod files;
mod layout;
pub(super) mod manual;
mod platform;
mod profile;
#[cfg(feature = "bundled-mod")]
mod presence;
mod survey;
use backend::{Cached, Host};
use earth_launcher::player::Performance;
use earth_transport::{Options, StartError};
use earth_world::{server_flags::Value, startup::Plan};
use earth_world_host::{
    elevation::mirror,
    world::{first_pool::Pool, revision::Session, Description, World},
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
    if !matches!(plan.get("--offline"), Some(Value::Boolean(true)))
        || !matches!(plan.get("--imagery"), Some(Value::Imagery(None)))
        || text(plan, "--surface")? != "off"
        || text(plan, "--airports")? != "off"
        || text(plan, "--near-visual")? != "terrain"
    {
        return Err(invalid("use --offline --imagery off --surface off --airports off --near-visual terrain with a pinned DEM"));
    }
    Ok(())
}

fn start_error(e: StartError) -> io::Error {
    match e {
        StartError::Address(e) | StartError::Accept(e) | StartError::Watchdog(e) => e,
    }
}

pub(super) fn run(plan: &Plan, performance: &Performance) -> io::Result<()> {
    validate(plan)?;
    let Some(Value::Path(cache)) = plan.get("--cache-dir") else {
        return Err(invalid("--cache-dir"));
    };
    let root = layout::Layout::resolve(cache, |key| env::var_os(key))?;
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
        .resolve(None, Default::default())
        .map_err(invalid)?;
    let available = std::thread::available_parallelism().map_or(1, usize::from);
    // At most one job per CPU and a separate, small ground query pool.
    // Divide a single decoded cache budget across all workers.
    let workers = (integer(plan, "--workers")? as usize)
        .clamp(1, 64)
        .min(available)
        .min(usize::from(performance.choices.cores.unwrap_or(64)));
    let ground = workers.min(2);
    let mut tiles = budget.caches.dem_tiles.max(0) as usize;
    let window_mib = mirror::terrain::WINDOW_MIB;
    let reuse = tiles >= window_mib + 8 * (workers + ground)
        && env::var_os("BNGE_TERRAIN_REUSE").is_none_or(|v| v != "0");
    if reuse {
        tiles -= window_mib;
    }
    let tile_mib = (tiles / (workers + ground)).min(512);
    if tile_mib < 4 {
        return Err(invalid(
            "insufficient decoded elevation budget for this worker count",
        ));
    }
    let shutdown = platform::Shutdown::install()?;
    let (sid, dir, marker) = reserve(profile)?;
    let version = include_str!("../../../VERSION").trim();
    let info = Description {
        session: sid.clone(),
        version: version.to_owned(),
        app_version: version.to_owned(),
        privacy_region: "neutral".into(),
        release: String::new(),
        far_format: text(plan, "--far-format")?.to_owned(),
        near_visual: "terrain".into(),
        attribution:
            "Elevation: Mapterhorn (https://mapterhorn.com/attribution), AWS Terrain Tiles / Mapzen"
                .into(),
        format: if cells == 64 { 4 } else { 3 },
        cells,
        block,
        square: f64::from(plan.square),
        available: Default::default(),
        clouds: false,
        sea: false,
        extra: Default::default(),
    };
    let capacity = workers * 2;
    let pool = Pool::new(
        Arc::new(Session::new(&dir)?),
        root.to_owned(),
        tile_mib as u16,
        workers,
        capacity,
    )?;
    if reuse {
        pool.enable_window();
    }
    let service = Cached {
        gravity: None,
        profile: std::path::absolute(profile)?,
        info,
        pool,
        files: files::Files::start(dir.clone(), marker)?,
        capacity,
        fine,
        blocked: Default::default(),
        awaiting: Default::default(),
    };
    let mut host = Host::bind(
        port,
        Options::default(),
        World::new(service, Default::default()),
    )
    .map_err(start_error)?;
    host.service().backend.pool.attach(&host)?;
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
    host.enable_ground(
        ground,
        World::ground_anchor,
        move |zoom, lat, lon, cancel| {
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
        writeln!(out,"earthd listening on 127.0.0.1:{} session {sid} -> {} (cached terrain only, cells: {cells}, block: {block}, OFFLINE)",host.port(),dir.display())?;
        out.flush()?;
    }
    let mut swept = Instant::now();
    while !shutdown.requested() {
        // Socket reads, drained writes and completed terrain wake this
        // wait. The timeout bounds stop latency on an otherwise idle server.
        host.poll(Duration::from_millis(200));
        backend::finish(&mut host);
        if swept.elapsed() >= Duration::from_secs(30) {
            swept = Instant::now();
            // This mode tracks only its own session. The file worker
            // refreshes its marker. No detached game is presumed dead.
            let _ = host.begin_sweep(swept, None);
            host.retire_cached_anchors();
            host.service().backend.pool.expire_window();
        }
    }
    host.shutdown();
    host.service_mut().backend.pool.shutdown();
    backend::finish(&mut host);
    Ok(())
}
