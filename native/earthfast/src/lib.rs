//! Geometry kernels for the world server.
//! All coordinates are metres in the anchor's local frame, f64.
// Determinism (the Rust port plan's section 2.6; native/earthfast/clippy.toml lists the methods and types): no platform
// maths (dm::Dm instead), no powi / mul_add, no std HashMap / HashSet iteration order into an output, no std hasher
// whose keys vary per process or per Rust release. A site that needs one anyway carries a narrow #[allow(...)] with its
// reason; `cargo clippy` fails on a new one.
#![deny(clippy::disallowed_methods, clippy::disallowed_types, clippy::iter_over_hash_type)]
mod childenv;
mod cliffcuts;
mod cliffweight;
mod powerplants;
mod cellgrid;
mod clifftone;
mod mapcells;
mod cliffproject;
mod runwaymarks;
mod busbays;
mod climate;
mod cliffsurface;
mod cliffappearance;
mod wallfield;
mod cliffphoto;
mod lifetime;
mod cliffplacement;
mod rockmask;
mod clifffar;
mod rockuv;
mod cliffstock;
mod gameinstall;
mod trafficarrays;
mod jobrequest;
mod cliffground;
mod cliffselect;
mod rockridge;
mod clifflod;
mod rockgrid;
mod cliffdetail;
mod cliffstream;
mod deckfit;
mod deckpieces;
mod cliffstrips;
mod rockbands;
mod clifftransition;
mod cliffjoin;
use crate::dm::Dm;
mod companion;
mod dm;
mod roadsysbind;
mod roadareas;
mod roadneeds;
mod unalign;
mod island_kerb;
mod deckstacks;
mod deckreach;
mod demsample;
mod demtiles;
mod follow;
mod footlanding;
mod followprof;
mod raildeck;
mod ruralbank;
mod terrainready;
mod profileenable;
mod profilemsg;
mod profileprefs;
mod installflow;
mod reloadfiles;
mod reloadpipe;
mod restartpolicy;
mod provisional;
mod prewarm;
mod dembias;
mod regionaldem;
mod steamruntime;
mod lidarbc;
mod polardem;
mod launchcache;
mod dmmatmul;
mod species;
mod pyin;   // (species.rs' validated-input layer: the only reader of its callers' objects)
mod devctx;
mod reach;
mod imagerymask;
mod mapscreen;
mod devraster;
mod cog;
mod roofs;
mod model_lod;
mod onewayjoin;
mod osmtile;
mod osmrows;
mod textcol;
mod pages;
mod osmjoin;
mod lanesjoin;
mod worldprops;
mod domes;
mod roofphoto;
mod pins;
mod gravity;
mod polyproject;
mod lanesections;
mod manifest;
mod s3url;
mod netblock;
mod netfetch;
mod netstate;
mod netstats;
mod countrymap;
mod mirrorpaths;
mod sr16;
mod carriageway_solver;
mod carriageways;
mod spaceclouds;
mod cdaewrite;
mod cdaeshape;
mod cdaez;
mod cdaereader;
mod terraingrids;
mod texdds;
mod texdds_py;
mod texture_output;
mod textureinstall;
mod trafficoffsets;
mod textureplan;
mod trafficjbeam;
mod texturestamp;
mod trafficdae;
mod installfiles;
mod installerplan;
mod vehicleparts;
mod stockassets;
mod ambientmesh;
mod clearance;
mod riverindex;
mod latechanges;
mod f32z;
mod demmirror;
mod blockstore;
mod photopng;
mod packz;
mod gpu;
mod launchgpu;
mod traffic;
mod dsm;
mod vegmask;
mod vegcanopy;
mod roadgeom;
mod roadsmooth;
mod roadlayout;
mod roadshape;
mod shore;
mod shorepoints;
mod lowroads;
mod searaster;
mod photofill;
mod pitches;
mod ambience;
mod riverlines;
mod weather_derive;
mod snow_tables;
mod roadlevels;
mod snow; // winter W1 (BNE_WINTER): the hourly integer snow kernel (server/snow.py)
mod gradeguard;
mod turbines;
mod guidemesh;
mod power;
mod underpass;
mod riverflow;
mod coarseease;
mod junctionsnap;
mod vegvines;
mod landings;
mod embank;
mod openclear;
mod pointgrid;
mod tunnelcover;
mod tunnelapproach;
mod tunnelmouth;
mod tunnelchain;
mod tunnelopen;
mod tunnelroom;
mod tunnellevel;
mod tunnelarms;
mod tunnelbore;
mod tunnelside;
mod tunnelbeside;
mod tunnelstreet;
mod tunnelsill;
mod tunnellid;
mod decktube;
mod tunnelwhole;
mod tunnelramp;
mod tunnelrec;
mod portal;
mod portalclear;
mod gradesep;
mod lamps;
mod decks;
mod deckcurve;
mod deckjoints;
mod deckmerge;
mod bridgechain;
mod levels;
mod levelrules;
mod launchconsole;
mod tapers;
mod islands;
mod ribbons;
mod markrules;
mod groundpaint;
mod medians;
mod medianseat;
mod deautobahn;
mod navprofile;
mod signgeometry;
mod speedsigns;
mod roadsigns;
mod signpavement;
mod townsigns_de;
mod cacheindex;
mod dirsigns;
mod signlayout;
mod roaddelivery;
mod dirsigns_face;
mod threedshape;
mod threedyaw;
mod nvdb_signs;
mod cachemap;
mod abutfill;
mod terrainkey;
mod areacover;
mod gantryplan;
mod geo_frame;
mod tilesearch;
mod geotiles;
mod deckpath;
mod chaingraph;
mod geocontent;
mod modelbridge;
mod farcontent;
mod parkplan;
mod sidewalks;
mod townwalk;
mod roadz;
mod nvdb_marks;
mod nvdb_widths;
mod fartex;
mod rock_inputs;
mod photojpeg;
mod missindex;
mod leafon;
mod phenology;
mod snowfield; // local weather S1 (BNE_LOCAL_WEATHER=snowfield): band tables on the absolute 150 m grid, fused with snowobs
mod snowice; // local weather S1: the small and the wide lakes' ice per band row (server/snowfield.py)
mod snowlook;
mod surfacephoto;
mod snow_grid;
mod snowobs; // local weather S1: observed snow cover (NOAA IMS 1 km, GIBS MODIS / VIIRS NDSI) per band and aspect
mod snow_session;
mod snow_session_py;
mod roadforcing;
mod snowpack; // local weather S1b: the planet snow pack's format (decode, checks, replay, the builder's encoder)
#[cfg(feature = "snowpack-inputs")]
pub mod snowpack_inputs;
#[cfg(feature = "cloudmodel")]
pub mod cloudmodel;
mod roadstate; // local road state L1 (BNE_ROAD_STATE=local): road state per road geotile (server/roadstate.py)
mod roadsites;
mod snow_clock;
mod snowroad; // winter W3 (BNE_WINTER): snowy roads by plow class, sidewalks, snowbanks (server/snowroad.py)
mod photomesh;
mod deshadow;
mod colormatch;
mod mpwire;
mod finished_tile;
mod farglobal;
mod farowner;
mod skinholes;
mod skirtuv;
mod farlocal;
mod farcover;
mod farpvs;
mod farsel;
mod farhorizon;
mod dirtsteps;
mod drivefeat;
mod dirtnoise;
mod driveinputs;
mod racedig;
mod racejoin;
mod railmesh;
mod railstations;
mod catenary;
mod beammp;
mod railfit;
mod gridinterp;
mod imageryprep;
mod photobudget;
mod dejunction;
mod streetlabels;
mod highwayroutes;
mod host;
mod server_flags;
mod perfclean;
mod process;
mod privacyregion;
mod telemetry;
mod launchcrash;
mod membudget;
mod cpu_detection;
mod cpu_split;
mod memwatch;
mod memrecords;
mod placedest;
mod preload;
mod warmpriority;
mod worker_sizing;
mod mdhtml;
mod steamoptions;
mod steamlaunch;
#[cfg(unix)]
mod shaderstamp;
mod localization;
mod reportpack;
mod report_counts;
mod farrestore;
mod retirement;
mod pruning;
mod roadlanes;
mod roadlayer;
mod laneclear;
mod propassembly;
mod waytags;
mod pmtiles;
mod airtraffic;
mod gamelifecycle;
mod radio;
mod underdeck;
mod deckbranches;
mod deckcover;
mod deckground;
mod launchchoice;
mod guideink;
mod gamelog;
mod railseam;
mod stageshare;
mod terrainio;
mod terrainpacks;
mod warm;
mod terraintex;
mod classgrid;
mod frontage;
mod frontrefine;
mod linethin;
mod furnstations;
mod apppaths;
mod delineators;
mod stationgeom;
mod busground;
mod randomplace;
mod startplace;
mod busstation;
mod bridgepiers;
mod girders;
mod surveyage;
mod railpiers;
mod bdtopo;
mod hedgerows;
mod linuxchoice;
mod workerinit;
mod nycmassing;
mod rooftop;
mod bldmesh;
mod placedetails;
mod specs;
mod gsrows;
mod places;
// Routing, place lookup and directions.
mod directions;
mod geocode_providers;
mod geocode_ranking;
mod tileownership;
mod geopoint;
mod groundahead;
mod lateareas;
mod map_labels;
mod place_names;
mod placecandidates;
mod places_api;
mod routeahead;
mod routegeometry;
mod routestations;
mod routeprovider;
mod routeresponse;
mod shieldspacing;

mod planends;
mod planio;
mod planset;
mod corridor;
mod sharehelper;
mod approach;
mod junctions;
mod wallsindex;
mod mpshare;
mod roadwalls;
mod mappedlamps;
mod vegclumps;
mod natural;
mod seacodec;
mod roadwear;
mod roadsettings;
mod roadrevision;
mod roadtone;
mod railbeds;
mod railprof;
mod raildrawn;
mod tagindex;
mod railindex;
mod railnode;
mod stationzone;
mod seawater;
mod shellbottom;
mod seapolygons;
mod subpoly;
mod parkclear;
mod vegseat;
mod railunder;
mod railcrossings;
mod featurebounds;
mod railspans;
mod osmml;
mod buildingfilter;
mod railxing;
mod crossingkits;
mod roadnet;
mod structures;
mod osmtagshards;
mod buildyears;
mod buildcolours;
mod wearplan;
mod gradebins;
mod batter;
mod par;
mod bc1fast;
mod bc7;
mod l0roads;
mod groundphoto;
mod genground;
mod bakepack;
mod ggshapes;
mod ggshade;
mod layerfold;
mod terrainblock;
mod relief;
mod blockgrid;
mod chunkcache;
mod blockphoto;
mod terrainfresh;
mod gutter;
mod farstandin;
mod landcover;
mod roadsurf;
mod levelways;
mod meshtrim;
mod cdaebody;
mod cdaeshade;
mod meshparts;
mod cdaematerials;
mod shelterfit;
mod shopwalls;
mod tilecuts;
mod bldclear;
mod modelfit;
mod tilepacks;
mod tilevotes;
mod bnwt;
mod cip;
mod routemarker;
mod quality;

// Source and packaged launcher, add-ons, radio and graphics settings.
mod addon_registry;
mod addon_store;
mod launchlocation;
mod launchprofile;
mod radio_controls;
mod radio_directory;
mod startsupervisor;
mod worldgraphics;

mod aerialcov;
mod decisions;
mod decslice;  // the decision archives' digests (tq567: decisions.canonical / slice_digest / dep_digest / ring)
mod decslice_core;
mod experiment;
mod lidarz;
mod jobtrace;  // the opt-in job trace (tq384 stage 0, server/jobtrace.py)
mod demledger;  // tq334's session answer ledger (server/demledger.py): loopback listener on Rust threads
mod launchmonitor;
mod paintlist;
mod surfacepolygons;
mod paintpar;
mod nearcross;

use std::cell::Cell;
use numpy::{PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3, IntoPyArray};
use pyo3::types::PyBytes;
use pyo3::prelude::*;

/// Work (about the number of inner-loop steps) below which a kernel keeps the GIL: a thread that lets it go waits for
/// it again behind the interpreter's busy threads, up to the switch interval (5 ms), so a call of a few microseconds
/// cost milliseconds (the server's event loop on a Steam Deck spent ~22 s of a Baltimore teleport there, 2026-10-20).
const RELEASE_MIN: usize = 200_000;

#[pyfunction]
fn s3_dualstack_url(url: &str, authorized: bool) -> String {
    s3url::dualstack_url(url, authorized)
}

fn release<T, F>(py: Python<'_>, work: usize, f: F) -> T
where
    F: pyo3::marker::Ungil + FnOnce() -> T,
    T: pyo3::marker::Ungil,
{
    if work >= RELEASE_MIN { py.detach(f) } else { f() }
}


/// Even-odd point-in-polygon (the polygon's last vertex joins its first), as islands._inside.
#[inline]
fn inside(px: &[f64], py: &[f64], x: f64, y: f64) -> bool {
    let n = px.len();
    let mut c = false;
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi, xj, yj) = (px[i], py[i], px[j], py[j]);
        if (yi > y) != (yj > y) {
            let dy = if yj - yi == 0.0 { 1e-12 } else { yj - yi };
            if x < (xj - xi) * (y - yi) / dy + xi {
                c = !c;
            }
        }
        j = i;
    }
    c
}

/// Distance from (x, y) to segment a-b.
#[inline]
fn seg_dist(ax: f64, ay: f64, bx: f64, by: f64, x: f64, y: f64) -> f64 {
    let (dx, dy) = (bx - ax, by - ay);
    let l2 = (dx * dx + dy * dy).max(1e-12);
    let t = (((x - ax) * dx + (y - ay) * dy) / l2).clamp(0.0, 1.0);
    let (qx, qy) = (ax + dx * t - x, ay + dy * t - y);
    (qx * qx + qy * qy).sqrt()
}

/// Is (x, y) within its segment's half width of any segment (segs: (m, 4) ax ay bx by, hw: (m,))?
#[inline]
fn near_any(segs: &[[f64; 4]], hw: &[f64], x: f64, y: f64) -> bool {
    segs.iter().zip(hw).any(|(s, &h)| seg_dist(s[0], s[1], s[2], s[3], x, y) <= h)
}

fn to_segs(segs: &PyReadonlyArray2<f64>) -> Vec<[f64; 4]> {
    let a = segs.as_array();
    a.rows().into_iter().map(|r| [r[0], r[1], r[2], r[3]]).collect()
}

/// islands._island_ring's ray march: from (cx, cy) along `rays` evenly spaced directions, in steps of `step` up to
/// rmax, the last point inside poly and clear of every segment's half width. Returns (rays, 2).
#[pyfunction(signature = (poly, segs, hw, cx, cy, rays, step, rmax, refine=false))]
fn island_ring_rays<'py>(py: Python<'py>, poly: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                         hw: PyReadonlyArray1<'py, f64>, cx: f64, cy: f64, rays: usize, step: f64, rmax: f64, refine: bool)
                         -> Bound<'py, PyArray2<f64>> {
    let p = poly.as_array();
    let px: Vec<f64> = p.column(0).to_vec();
    let pys: Vec<f64> = p.column(1).to_vec();
    let s = to_segs(&segs);
    let h = hw.as_slice().unwrap().to_vec();
    let out = release(py, px.len() * s.len().max(1), || {
        island_kerb::Boundary { x: &px, y: &pys, segments: &s, half: &h }.rays([cx, cy], rays, step, rmax, refine)
    });
    numpy::ndarray::Array2::from_shape_vec((rays, 2), out.into_iter().flatten().collect()).unwrap().into_pyarray(py)
}

/// A plain traffic island's outer kerb, traced from the inside of its band.
#[pyfunction]
fn island_band_ring<'py>(py: Python<'py>, poly: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                         hw: PyReadonlyArray1<'py, f64>, cx: f64, cy: f64, rays: usize, step: f64,
                         rmax: f64, radius: f64) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let p = poly.as_array();
    if p.ncols() != 2 || p.nrows() < 3 || segs.as_array().ncols() != 4
        || segs.as_array().nrows() != hw.as_array().len() || hw.as_array().is_empty() || rays < 3
        || !(step.is_finite() && step > 0.0 && rmax.is_finite() && rmax > 0.0
             && radius.is_finite() && radius > 0.0) {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid island polygon, carriageways or band dimensions"));
    }
    let (x, y) = (p.column(0).to_vec(), p.column(1).to_vec());
    let s = to_segs(&segs);
    let h = hw.as_array().to_vec();
    let out = py.detach(|| island_kerb::Boundary { x: &x, y: &y, segments: &s, half: &h }
                        .band([cx, cy], rays, step, rmax, radius));
    Ok(numpy::ndarray::Array2::from_shape_vec((out.len(), 2), out.into_iter().flatten().collect()).unwrap().into_pyarray(py))
}

/// As island_band_ring, with a narrower band where the island has no room for one of radius: (ring, the band's width) or
/// None for less than narrowest.
#[pyfunction]
fn island_band_fit<'py>(py: Python<'py>, poly: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                        hw: PyReadonlyArray1<'py, f64>, cx: f64, cy: f64, rays: usize, step: f64,
                        rmax: f64, radius: f64, narrowest: f64)
                        -> PyResult<Option<(Bound<'py, PyArray2<f64>>, f64)>> {
    let p = poly.as_array();
    if p.ncols() != 2 || p.nrows() < 3 || segs.as_array().ncols() != 4
        || segs.as_array().nrows() != hw.as_array().len() || hw.as_array().is_empty() || rays < 3
        || !(step.is_finite() && step > 0.0 && rmax.is_finite() && rmax > 0.0
             && radius.is_finite() && narrowest > 0.0 && radius >= narrowest) {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid island polygon, carriageways or band dimensions"));
    }
    let (x, y) = (p.column(0).to_vec(), p.column(1).to_vec());
    let s = to_segs(&segs);
    let h = hw.as_array().to_vec();
    let out = py.detach(|| island_kerb::Boundary { x: &x, y: &y, segments: &s, half: &h }
                        .band_fit([cx, cy], rays, step, rmax, radius, narrowest));
    Ok(out.map(|(ring, width)| {
        let ring = numpy::ndarray::Array2::from_shape_vec((ring.len(), 2), ring.into_iter().flatten().collect()).unwrap();
        (ring.into_pyarray(py), width)
    }))
}

/// Indices of later kerbs that follow an earlier outline within the tolerance.
#[pyfunction]
fn duplicate_island_bands(py: Python<'_>, rings: Vec<PyReadonlyArray2<'_, f64>>, tolerance: f64) -> PyResult<Vec<usize>> {
    let mut paths = Vec::with_capacity(rings.len());
    for ring in rings {
        let r = ring.as_array();
        if r.ncols() < 2 || r.nrows() < 3 || !(tolerance.is_finite() && tolerance > 0.0) {
            return Err(pyo3::exceptions::PyValueError::new_err("invalid island kerb or tolerance"));
        }
        paths.push(r.rows().into_iter().map(|p| [p[0], p[1]]).collect());
    }
    Ok(py.detach(|| island_kerb::duplicate_bands(&paths, tolerance)))
}

/// Point-in-polygon for many points: pts (n, 2) -> bool (n,).
#[pyfunction]
fn points_inside<'py>(py: Python<'py>, poly: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>)
                      -> Bound<'py, PyArray1<bool>> {
    let p = poly.as_array();
    let px: Vec<f64> = p.column(0).to_vec();
    let pys: Vec<f64> = p.column(1).to_vec();
    let q = pts.as_array();
    let v: Vec<bool> = q.rows().into_iter().map(|r| inside(&px, &pys, r[0], r[1])).collect();
    v.into_pyarray(py)
}

/// Distance from each point to the nearest of the polyline's segments: line (k, 2), pts (n, 2) -> (n,).
#[pyfunction]
fn polyline_dist<'py>(py: Python<'py>, line: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>)
                      -> Bound<'py, PyArray1<f64>> {
    polyline_dist_core(line.as_array(), pts.as_array()).into_pyarray(py)
}

/// polyline_dist on views.
pub(crate) fn polyline_dist_core(l: numpy::ndarray::ArrayView2<f64>, q: numpy::ndarray::ArrayView2<f64>) -> Vec<f64> {
    let k = l.nrows();
    q.rows().into_iter().map(|r| {
        let mut best = f64::INFINITY;
        for i in 0..k.saturating_sub(1) {
            let d = seg_dist(l[[i, 0]], l[[i, 1]], l[[i + 1, 0]], l[[i + 1, 1]], r[0], r[1]);
            if d < best { best = d; }
        }
        best
    }).collect()
}

/// furniture._clear: is (px, py) farther than its segment's half width + margin from every segment not owned by
/// `own` (segs (m, 4), half (m,), owner (m,) as i64)?
#[pyfunction]
fn clear_of(segs: PyReadonlyArray2<f64>, half: PyReadonlyArray1<f64>, owner: PyReadonlyArray1<i64>, px: f64, py: f64,
            own: i64, margin: f64) -> bool {
    let s = segs.as_array();
    let h = half.as_slice().unwrap();
    let o = owner.as_slice().unwrap();
    for i in 0..s.nrows() {
        if o[i] == own {
            continue;
        }
        if seg_dist(s[[i, 0]], s[[i, 1]], s[[i, 2]], s[[i, 3]], px, py) < h[i] + margin {
            return false;
        }
    }
    true
}

/// The GPU the kernels run on ("name (backend)"), or None (no usable GPU, or BNGE_GPU=0): callers keep their CPU
/// path. Made on first use.
#[pyfunction]
fn gpu_name(py: Python<'_>) -> Option<String> {
    py.detach(|| gpu::get().map(|g| g.name.clone()))
}

/// 650: the GPU service's view for the server's log (gpu.rs): {"describe": one line (adapter, backend, driver, PCI
/// ids, Windows' preemption granularity, the Deck's gate), "name", "backend", "driver", "deck", "preempt_compute"},
/// or None without a device (made on first use, as gpu_name).
#[pyfunction]
fn gpu_info<'py>(py: Python<'py>) -> PyResult<Option<Bound<'py, pyo3::types::PyDict>>> {
    let Some(g) = py.detach(gpu::get) else { return Ok(None) };
    let d = pyo3::types::PyDict::new(py);
    d.set_item("describe", gpu::describe(g))?;
    d.set_item("name", &g.info.name)?;
    d.set_item("backend", format!("{:?}", g.info.backend))?;
    d.set_item("driver", format!("{} {}", g.info.driver, g.info.driver_info).trim().to_string())?;
    d.set_item("deck", gpu::deck())?;
    d.set_item("preempt_compute", g.preempt.map(|p| p.1))?;
    Ok(Some(d))
}

/// 650: the calling thread's last GPU kernel call (gpu.rs CallStat), or None: {"kernel", "submits", "wait_s",
/// "max_submit_s", "up_bytes", "down_bytes", "wall_s", "ok"}.
#[pyfunction]
fn gpu_last<'py>(py: Python<'py>) -> PyResult<Option<Bound<'py, pyo3::types::PyDict>>> {
    let Some(s) = gpu::last() else { return Ok(None) };
    let d = pyo3::types::PyDict::new(py);
    d.set_item("kernel", s.kernel)?;
    d.set_item("submits", s.submits)?;
    d.set_item("wait_s", s.wait_s)?;
    d.set_item("max_submit_s", s.max_submit_s)?;
    d.set_item("up_bytes", s.up_bytes)?;
    d.set_item("down_bytes", s.down_bytes)?;
    d.set_item("wall_s", s.wall_s)?;
    d.set_item("ok", s.ok)?;
    Ok(Some(d))
}

/// 650: the process's GPU kernel totals, {kernel: {"calls", "fails", "submits", "wait_s", "wall_s", "max_submit_s",
/// "up_bytes", "down_bytes"}} (reset: start again from zero).
#[pyfunction]
fn gpu_stats<'py>(py: Python<'py>, reset: bool) -> PyResult<Bound<'py, pyo3::types::PyDict>> {
    let out = pyo3::types::PyDict::new(py);
    for (k, t) in gpu::totals(reset) {
        let d = pyo3::types::PyDict::new(py);
        d.set_item("calls", t.calls)?;
        d.set_item("fails", t.fails)?;
        d.set_item("submits", t.submits)?;
        d.set_item("wait_s", t.wait_s)?;
        d.set_item("wall_s", t.wall_s)?;
        d.set_item("max_submit_s", t.max_submit_s)?;
        d.set_item("up_bytes", t.up_bytes)?;
        d.set_item("down_bytes", t.down_bytes)?;
        out.set_item(k, d)?;
    }
    Ok(out)
}

/// 650: may a kernel run on the GPU now (gpu.rs allowed: a Steam Deck only while parked or loading)?
#[pyfunction]
fn gpu_allowed() -> bool {
    gpu::allowed()
}

/// 650: a pose for the Deck's gate (gpu.rs note_pose; the server's pose handler calls it itself): speed m/s, loading.
#[pyfunction]
fn gpu_note_pose(speed: f64, loading: bool) {
    gpu::note_pose(speed, loading)
}

/// 650: the Deck's gate: (deck, seconds standing or None before the first moving pose, allowed).
#[pyfunction]
fn gpu_gate() -> (bool, Option<f64>, bool) {
    (gpu::deck(), gpu::standing_s(), gpu::allowed())
}

/// 650: lets go of the block encoders' kept GPU buffers unused for idle_s (0: all); the bytes still kept.
#[pyfunction]
fn gpu_trim(py: Python<'_>, idle_s: f64) -> u64 {
    py.detach(|| gpu::trim_idle(std::time::Duration::from_secs_f64(idle_s.max(0.0))))
}

/// colormatch.detect_seams' angle loop on the GPU (gpu.rs): src (7, h, w) float32 = [w, w*L_0 .. w*L_5]. Returns
/// (best [h, w], ang [h, w], D [h, w, 3]) float32. RuntimeError when there is no GPU or it failed.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn seam_detect_gpu<'py>(py: Python<'py>, src: PyReadonlyArray3<'py, f32>, n_ang: usize, half: i32, depth: i32,
                        offs: Vec<i32>, full: f32, gate: f32, agree: f32, min_valid: u32)
                        -> PyResult<(Bound<'py, PyArray2<f32>>, Bound<'py, PyArray2<f32>>, Bound<'py, numpy::PyArray3<f32>>)> {
    let v = src.as_array();
    let (c, h, w) = (v.shape()[0], v.shape()[1], v.shape()[2]);
    if c != 7 {
        return Err(pyo3::exceptions::PyValueError::new_err("seam_detect_gpu: src must be (7, h, w)"));
    }
    let data: Vec<f32> = v.iter().copied().collect();
    let out = py.detach(|| {
        let g = gpu::get().ok_or_else(|| "no GPU".to_string())?;
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            gpu::seam_detect(g, &data, h, w, n_ang, half, depth, &offs, full, gate, agree, min_valid)
        })).unwrap_or_else(|_| Err("the GPU kernel panicked".to_string()))
    }).map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
    let n = h * w;
    let best = numpy::ndarray::Array2::from_shape_vec((h, w), out[..n].to_vec()).unwrap();
    let ang = numpy::ndarray::Array2::from_shape_vec((h, w), out[n..2 * n].to_vec()).unwrap();
    let mut d = numpy::ndarray::Array3::<f32>::zeros((h, w, 3));
    for ch in 0..3 {
        for i in 0..n {
            d[[i / w, i % w, ch]] = out[(2 + ch) * n + i];
        }
    }
    Ok((best.into_pyarray(py), ang.into_pyarray(py), d.into_pyarray(py)))
}

/// BC1 blocks of several images (a texture's mip levels: [(h, w, 3) uint8]) on the GPU (gpu.rs): one bytes object
/// per image, as bc1_encode's (float32 maths: a few blocks can differ from it). RuntimeError: no GPU or it failed.
#[pyfunction]
fn bc1_encode_gpu<'py>(py: Python<'py>, imgs: Vec<PyReadonlyArray3<'py, u8>>) -> PyResult<Vec<Bound<'py, PyBytes>>> {
    let data: Vec<(usize, usize, Vec<u8>)> = imgs.iter().map(|a| {
        let v = a.as_array();
        (v.shape()[1], v.shape()[0], v.iter().copied().collect())
    }).collect();
    let out = py.detach(|| {
        let g = gpu::get().ok_or_else(|| "no GPU".to_string())?;
        let refs: Vec<(usize, usize, &[u8])> = data.iter().map(|(w, h, b)| (*w, *h, b.as_slice())).collect();
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| gpu::bc1_encode(g, &refs)))
            .unwrap_or_else(|_| Err("the GPU kernel panicked".to_string()))
    }).map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
    Ok(out.iter().map(|b| PyBytes::new(py, b)).collect())
}

/// BC7 (mode 6) blocks of several RGBA images (a texture's mip levels: [(h, w, 4) uint8]) on the GPU (gpu.rs): one
/// bytes object per image, as bc7_encode's (float32 maths: a few blocks can differ from it). RuntimeError: no GPU or
/// it failed.
#[pyfunction]
fn bc7_encode_gpu<'py>(py: Python<'py>, imgs: Vec<PyReadonlyArray3<'py, u8>>) -> PyResult<Vec<Bound<'py, PyBytes>>> {
    let mut refs: Vec<(usize, usize, &[u8])> = Vec::with_capacity(imgs.len());
    for a in &imgs {
        let sh = a.as_array().shape().to_vec();
        if sh[2] != 4 {
            return Err(pyo3::exceptions::PyValueError::new_err("bc7_encode_gpu: (h, w, 4) images"));
        }
        let b = a.as_slice().map_err(|_| pyo3::exceptions::PyValueError::new_err("bc7_encode_gpu: contiguous images"))?;
        refs.push((sh[1], sh[0], b));
    }
    let out = py.detach(|| {
        let g = gpu::get().ok_or_else(|| "no GPU".to_string())?;
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| gpu::bc7_encode(g, &refs)))
            .unwrap_or_else(|_| Err("the GPU kernel panicked".to_string()))
    }).map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
    Ok(out.iter().map(|b| PyBytes::new(py, b)).collect())
}

/// roads._crossings: (part index, arc m along it, x, y) where a ground road crosses a deck part. Parts and ground
/// lines are polylines one after another (pts (n, 2), starts (L + 1,), the last: n); per part, per ground line whose
/// box meets the part's, per ground segment in order, the part's segments in order: numpy's float64 arithmetic of the
/// Python it replaces (the underpass and bridge-approach planning's hot loop, 2026-10-22).
#[pyfunction]
fn segment_crossings(
    py: Python<'_>,
    parts: PyReadonlyArray2<f64>,
    part_starts: PyReadonlyArray1<i64>,
    ground: PyReadonlyArray2<f64>,
    ground_starts: PyReadonlyArray1<i64>,
) -> Vec<(usize, f64, f64, f64)> {
    segment_crossings_g(py, parts, part_starts, ground, ground_starts)
        .into_iter().map(|(pi, _g, arc, x, y)| (pi, arc, x, y)).collect()
}

/// segment_crossings with each crossing's ground line too: (part index, ground line index, arc m, x, y), in the same
/// order (per part, per ground line, ...): one call for many ground lines, each line's crossings as its own call's
/// (Grader._lower_underpasses called it once per road plan, ~8600 calls per 16 city road tiles, 2026-10-26).
#[pyfunction]
fn segment_crossings_g(
    py: Python<'_>,
    parts: PyReadonlyArray2<f64>,
    part_starts: PyReadonlyArray1<i64>,
    ground: PyReadonlyArray2<f64>,
    ground_starts: PyReadonlyArray1<i64>,
) -> Vec<(usize, usize, f64, f64, f64)> {
    let (pa, ps, ga, gs) = (parts.as_array(), part_starts.as_array(), ground.as_array(), ground_starts.as_array());
    py.detach(|| segment_crossings_core(pa, ps, ga, gs))
}

/// segment_crossings_g on lists of lines: parts and ground each a list of float64 (k, >= 2) arrays (their first two
/// columns), packed here: roads._crossings / _crossings_by stacked them in numpy on every call (~1 % of a 16-tile
/// Fells Point probe's CPU, 2026-11-12). 240.
#[pyfunction]
fn segment_crossings_lists(py: Python<'_>, parts: Vec<PyReadonlyArray2<'_, f64>>, ground: Vec<PyReadonlyArray2<'_, f64>>)
                           -> PyResult<Vec<(usize, usize, f64, f64, f64)>> {
    fn pack(lines: &[PyReadonlyArray2<'_, f64>]) -> PyResult<(numpy::ndarray::Array2<f64>, numpy::ndarray::Array1<i64>)> {
        let n: usize = lines.iter().map(|l| l.as_array().nrows()).sum();
        let mut pts = numpy::ndarray::Array2::<f64>::zeros((n, 2));
        let mut starts = numpy::ndarray::Array1::<i64>::zeros(lines.len() + 1);
        let mut k = 0usize;
        for (j, l) in lines.iter().enumerate() {
            let a = l.as_array();
            if a.ncols() < 2 && a.nrows() > 0 {
                return Err(pyo3::exceptions::PyValueError::new_err("segment_crossings_lists: lines (k, >= 2)"));
            }
            for r in 0..a.nrows() {
                pts[[k, 0]] = a[[r, 0]];
                pts[[k, 1]] = a[[r, 1]];
                k += 1;
            }
            starts[j + 1] = k as i64;
        }
        Ok((pts, starts))
    }
    let (pa, ps) = pack(&parts)?;
    let (ga, gs) = pack(&ground)?;
    Ok(py.detach(|| segment_crossings_core(pa.view(), ps.view(), ga.view(), gs.view())))
}

/// segment_crossings_g on views (gradesep's underpasses call it in Rust).
pub(crate) fn segment_crossings_core(pa: numpy::ndarray::ArrayView2<f64>, ps: numpy::ndarray::ArrayView1<i64>,
                                     ga: numpy::ndarray::ArrayView2<f64>, gs: numpy::ndarray::ArrayView1<i64>)
                                     -> Vec<(usize, usize, f64, f64, f64)> {
    // (a part's runs of segments the ground segment cannot cross passed over, as for the railways: the same arithmetic
    // bounded, so the same crossings; a viaduct's 600 segments were each tried against every street round it)
    segment_crossings_scan::<true>(pa, ps, ga, gs)
}

fn segment_crossings_scan<const RAIL_RUNS: bool>(pa: numpy::ndarray::ArrayView2<f64>, ps: numpy::ndarray::ArrayView1<i64>,
                                                 ga: numpy::ndarray::ArrayView2<f64>, gs: numpy::ndarray::ArrayView1<i64>)
                                                 -> Vec<(usize, usize, f64, f64, f64)> {
    let np_ = ps.len().saturating_sub(1);
    let ng = gs.len().saturating_sub(1);
    {
        let bbox = |a: &numpy::ndarray::ArrayView2<f64>, i0: usize, i1: usize| {
            let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
            for k in i0..i1 {
                x0 = x0.min(a[[k, 0]]); x1 = x1.max(a[[k, 0]]);
                y0 = y0.min(a[[k, 1]]); y1 = y1.max(a[[k, 1]]);
            }
            (x0, y0, x1, y1)
        };
        let gbox: Vec<_> = (0..ng).map(|g| bbox(&ga, gs[g] as usize, gs[g + 1] as usize)).collect();
        let mut out = Vec::new();
        for pi in 0..np_ {
            let (i0, i1) = (ps[pi] as usize, ps[pi + 1] as usize);
            if i1 < i0 + 2 { continue; }
            let (lx0, ly0, lx1, ly1) = bbox(&pa, i0, i1);
            let mut s = vec![0.0f64; i1 - i0];
            for k in 1..(i1 - i0) {
                let dx = pa[[i0 + k, 0]] - pa[[i0 + k - 1, 0]];
                let dy = pa[[i0 + k, 1]] - pa[[i0 + k - 1, 1]];
                s[k] = s[k - 1] + dx.dhypot(dy);
            }
            let runs = if RAIL_RUNS && i1 - i0 > railcrossings::RUN_SEGMENTS {
                railcrossings::segment_runs(pa, i0, i1)
            } else { Vec::new() };
            for g in 0..ng {
                let (gx0, gy0, gx1, gy1) = gbox[g];
                if gx1 < lx0 || gx0 > lx1 || gy1 < ly0 || gy0 > ly1 { continue; }
                let (j0, j1) = (gs[g] as usize, gs[g + 1] as usize);
                for k in j0..j1.saturating_sub(1) {
                    let (ax, ay) = (ga[[k, 0]], ga[[k, 1]]);
                    let (dx, dy) = (ga[[k + 1, 0]] - ax, ga[[k + 1, 1]] - ay);
                    let mut test = |j: usize| {
                        let (px, py_) = (pa[[i0 + j, 0]], pa[[i0 + j, 1]]);
                        let (rx, ry) = (pa[[i0 + j + 1, 0]] - px, pa[[i0 + j + 1, 1]] - py_);
                        let den = rx * dy - ry * dx;
                        if !(den.abs() > 1e-12) { return; }
                        let (apx, apy) = (ax - px, ay - py_);
                        let t = (apx * dy - apy * dx) / den;
                        let u = (apx * ry - apy * rx) / den;
                        if t >= 0.0 && t <= 1.0 && u >= 0.0 && u <= 1.0 {
                            out.push((pi, g, s[j] + t * (s[j + 1] - s[j]), px + t * rx, py_ + t * ry));
                        }
                    };
                    if runs.is_empty() {
                        (0..i1 - i0 - 1).for_each(test);
                    } else {
                        for run in &runs {
                            if run.can_cross(ax, ay, dx, dy) {
                                run.segments.clone().for_each(&mut test);
                            }
                        }
                    }
                }
            }
        }
        out
    }
}


/// roads._under_decks: which points (xy (k, 2), road heights z (k,)) lie under a bridge deck: per deck chunk (its
/// points pts (n, 3) one chunk after another, starts (C + 1,)), the point's nearest segment (the first of equals, as
/// numpy's argmin of _seg_dist) within reach (C,) and the deck's lower end there over (or more) above z. numpy's
/// float64 arithmetic of the Python it replaces, bit for bit (retaining_walls' largest cost, 2026-10-25).
#[pyfunction]
fn under_decks(py: Python<'_>, xy: PyReadonlyArray2<f64>, z: PyReadonlyArray1<f64>, pts: PyReadonlyArray2<f64>,
               starts: PyReadonlyArray1<i64>, reach: PyReadonlyArray1<f64>, over: f64) -> Vec<bool> {
    let (p, z, d, st, r) = (xy.as_array(), z.as_array(), pts.as_array(), starts.as_array(), reach.as_array());
    let k = p.nrows();
    let nc = st.len().saturating_sub(1);
    py.detach(|| {
        let mut out = vec![false; k];
        for c in 0..nc {
            let (j0, j1) = (st[c] as usize, st[c + 1] as usize);
            if j1 < j0 + 2 { continue; }
            let segs: Vec<[f64; 5]> = (j0..j1 - 1).map(|j| {
                let (ax, ay) = (d[[j, 0]], d[[j, 1]]);
                let (bx, by) = (d[[j + 1, 0]] - ax, d[[j + 1, 1]] - ay);
                [ax, ay, bx, by, (bx * bx + by * by).max(1e-12)]
            }).collect();
            for i in 0..k {
                if out[i] { continue; }
                let (px, py_) = (p[[i, 0]], p[[i, 1]]);
                let (mut best, mut bj) = (f64::INFINITY, usize::MAX);
                for (n, g) in segs.iter().enumerate() {
                    let (apx, apy) = (px - g[0], py_ - g[1]);
                    let t = ((apx * g[2] + apy * g[3]) / g[4]).clamp(0.0, 1.0);
                    let dd = (px - (g[0] + t * g[2])).dhypot(py_ - (g[1] + t * g[3]));
                    if dd < best || bj == usize::MAX { best = dd; bj = n; }
                }
                if bj == usize::MAX || !(best <= r[c]) { continue; }
                let j = j0 + bj;
                let dz = d[[j, 2]].min(d[[j + 1, 2]]) - z[i];
                if dz >= over { out[i] = true; }
            }
        }
        out
    })
}

/// cdae.face_normal_sum: vertex normals as the normalised sum of the adjacent faces' unit normals (positions (n, 3),
/// tris (m, 3)); numpy's float64 order: np.cross, np.linalg.norm, np.add.at over the first corners, then the second,
/// then the third (a mesh write's largest cost, 2026-10-25).
#[pyfunction]
fn face_normal_sum<'py>(py: Python<'py>, positions: PyReadonlyArray2<'py, f64>, tris: PyReadonlyArray2<'py, i64>)
                        -> Bound<'py, PyArray2<f64>> {
    let (p, t) = (positions.as_array(), tris.as_array());
    let (n, m) = (p.nrows(), t.nrows());
    let acc = py.detach(|| cdaeshade::core::normals(n, m,
        |i| [p[[i, 0]], p[[i, 1]], p[[i, 2]]],
        |i| [t[[i, 0]] as usize, t[[i, 1]] as usize, t[[i, 2]] as usize]));
    numpy::ndarray::Array2::from_shape_vec((n, 3), acc).unwrap().into_pyarray(py)
}

/// cdae._mesh_data's vertex order: the vertices in order of first use by the triangle list (tris (m, 3) into nverts),
/// and the triangles renumbered to it with the opposite winding. -> (order (k,), idx (m, 3)).
#[pyfunction]
fn first_use<'py>(py: Python<'py>, tris: PyReadonlyArray2<'py, i64>, nverts: usize)
                  -> (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<i64>>) {
    let t = tris.as_array();
    let m = t.nrows();
    let (order, idx) = py.detach(|| {
        let mut remap = vec![-1i64; nverts];
        let mut order = Vec::new();
        for i in 0..m {
            for k in 0..3 {
                let v = t[[i, k]] as usize;
                if remap[v] < 0 { remap[v] = order.len() as i64; order.push(v as i64); }
            }
        }
        let mut idx = vec![0i64; m * 3];
        for i in 0..m {
            for k in 0..3 { idx[i * 3 + k] = remap[t[[i, 2 - k]] as usize]; }
        }
        (order, idx)
    });
    (order.into_pyarray(py), numpy::ndarray::Array2::from_shape_vec((m, 3), idx).unwrap().into_pyarray(py))
}

/// End triangle (exclusive) of each draw object in an ordered index buffer. Shared
/// vertices count once per object, including when they occur twice in one triangle.
#[pyfunction]
fn mesh_part_ends(tris: PyReadonlyArray2<i64>, nverts: usize, limit: usize) -> PyResult<Vec<usize>> {
    let t = tris.as_array();
    if t.ncols() != 3 || limit < 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("expected triangles and room for three vertices"));
    }
    let mut seen = vec![usize::MAX; nverts];
    let mut ends = Vec::new();
    let mut count = 0;
    for (i, row) in t.rows().into_iter().enumerate() {
        let vs = [row[0] as usize, row[1] as usize, row[2] as usize];
        if vs.iter().any(|&v| v >= nverts) {
            return Err(pyo3::exceptions::PyValueError::new_err("vertex index outside mesh"));
        }
        let added = vs.iter().enumerate().filter(|&(j, &v)| seen[v] != ends.len() && !vs[..j].contains(&v)).count();
        if count + added > limit {
            ends.push(i);
            count = 0;
        }
        for v in vs {
            if seen[v] != ends.len() {
                seen[v] = ends.len();
                count += 1;
            }
        }
    }
    if t.nrows() > 0 { ends.push(t.nrows()); }
    Ok(ends)
}

/// railways._blocked: which points (xy (k, 2), bed heights z (k,)) lie on a crossing road at grade: per road (its
/// centre line pts (n, 3) [x, y, z] one road after another, starts (C + 1,)) the point's nearest segment (the first of
/// equals) nearer than reach (C,) with the road's height at that segment's start within dz of z (nearcross.rs: the
/// segments near each point from a grid). numpy's float64 arithmetic of the Python it replaced.
#[pyfunction]
fn near_crossers(py: Python<'_>, xy: PyReadonlyArray2<f64>, z: PyReadonlyArray1<f64>, pts: PyReadonlyArray2<f64>,
                 starts: PyReadonlyArray1<i64>, reach: PyReadonlyArray1<f64>, dz: f64) -> PyResult<Vec<bool>> {
    let (p, z, d, st, r) = (xy.as_array(), z.as_array(), pts.as_array(), starts.as_array(), reach.as_array());
    let (k, n) = (p.nrows(), d.nrows());
    let nc = st.len().saturating_sub(1);
    if p.ncols() < 2 || d.ncols() < 3 || z.len() != k || r.len() < nc
        || st.iter().any(|&v| v < 0 || v as usize > n) || (1..st.len()).any(|i| st[i] < st[i - 1]) {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "near_crossers: xy (k, 2), z (k,), pts (n, 3), starts rising within pts, reach (C,)"));
    }
    let pv: Vec<[f64; 2]> = (0..k).map(|i| [p[[i, 0]], p[[i, 1]]]).collect();
    let zv: Vec<f64> = z.iter().copied().collect();
    let dv: Vec<[f64; 3]> = (0..n).map(|j| [d[[j, 0]], d[[j, 1]], d[[j, 2]]]).collect();
    let sv: Vec<usize> = st.iter().map(|&v| v as usize).collect();
    let rv: Vec<f64> = r.iter().copied().collect();
    Ok(py.detach(|| nearcross::near_crossers(&pv, &zv, &dv, &sv, &rv, dz)))
}

/// grading.rail_yield_pieces: mask (k,) and the points whose arc (s (k,)) is within reach of a masked point's
/// (nearcross::grow_along).
#[pyfunction]
fn grow_along(s: PyReadonlyArray1<f64>, mask: PyReadonlyArray1<bool>, reach: f64) -> PyResult<Vec<bool>> {
    let (s, m) = (s.as_array(), mask.as_array());
    if s.len() != m.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("grow_along: s (k,), mask (k,)"));
    }
    let sv: Vec<f64> = s.iter().copied().collect();
    let mv: Vec<bool> = m.iter().copied().collect();
    Ok(nearcross::grow_along(&sv, &mv, reach))
}

/// roads.clip_polyline: the pieces of a polyline (pts (k, D >= 2), xy first) inside the box, Liang-Barsky per segment,
/// consecutive pieces joined (within 1e-6 in every column), as the Python: (points (n, D), starts (P + 1,)).
#[pyfunction]
fn clip_polyline<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, x0: f64, y0: f64, x1: f64, y1: f64)
                      -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i64>>) {
    let p = pts.as_array();
    let (k, dim) = (p.nrows(), p.ncols());
    let (data, starts) = py.detach(|| {
        let mut data: Vec<f64> = Vec::new();
        let mut starts: Vec<i64> = vec![0];
        let mut cur: Vec<Vec<f64>> = Vec::new();
        let flush = |cur: &mut Vec<Vec<f64>>, data: &mut Vec<f64>, starts: &mut Vec<i64>| {
            if cur.len() >= 2 {
                for r in cur.iter() { data.extend_from_slice(r); }
                starts.push((data.len() / dim) as i64);
            }
            cur.clear();
        };
        for i in 0..k.saturating_sub(1) {
            let (ax, ay) = (p[[i, 0]], p[[i, 1]]);
            let (dx, dy) = (p[[i + 1, 0]] - ax, p[[i + 1, 1]] - ay);
            let (mut t0, mut t1, mut ok) = (0.0f64, 1.0f64, true);
            for (pp, q) in [(-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)] {
                if pp == 0.0 {
                    if q < 0.0 { ok = false; break; }
                } else {
                    let t = q / pp;
                    if pp < 0.0 { if t > t0 { t0 = t; } } else if t < t1 { t1 = t; }
                }
            }
            if !ok || t0 > t1 {
                flush(&mut cur, &mut data, &mut starts);
                continue;
            }
            let pa: Vec<f64> = (0..dim).map(|c| p[[i, c]] + (p[[i + 1, c]] - p[[i, c]]) * t0).collect();
            let pb: Vec<f64> = (0..dim).map(|c| p[[i, c]] + (p[[i + 1, c]] - p[[i, c]]) * t1).collect();
            let joined = match cur.last() {
                None => false,
                Some(last) => {
                    let mut m = 0.0f64;
                    for c in 0..dim {
                        let v = (last[c] - pa[c]).abs();
                        if v.is_nan() { m = f64::NAN; break; }
                        if v > m { m = v; }
                    }
                    !(m > 1e-6)
                }
            };
            if !joined {
                flush(&mut cur, &mut data, &mut starts);
                cur.push(pa);
            }
            cur.push(pb);
            if t1 < 1.0 { flush(&mut cur, &mut data, &mut starts); }
        }
        flush(&mut cur, &mut data, &mut starts);
        (data, starts)
    });
    let n = data.len() / dim.max(1);
    (numpy::ndarray::Array2::from_shape_vec((n, dim), data).unwrap().into_pyarray(py), starts.into_pyarray(py))
}


/// roads._deck_crossings: (i, j, arc on i, arc on j) where polylines i < j cross away from their end points.
/// pts (n, 2) all lines one after another, starts (L + 1,) where each begins (the last: n). The pairs whose boxes
/// meet by a sweep along x (each line's boxes against all others' was the pool's square: BridgeProfiles._resolve asks
/// it again as each chain's pool grows, ~1.4 % of a cold Manhattan build, 2026-11-10), and of such a pair only the
/// segments within DECK_X_PAD_M of the other line's box; the same tests and the same order of hits, without the GIL.
#[pyfunction]
fn deck_crossings(py: Python<'_>, pts: PyReadonlyArray2<f64>, starts: PyReadonlyArray1<i64>)
                  -> Vec<(usize, usize, f64, f64)> {
    let pa = pts.as_array();
    let st = starts.as_array();
    let nl = st.len().saturating_sub(1);
    let rng: Vec<(usize, usize)> = (0..nl).map(|i| (st[i] as usize, st[i + 1] as usize)).collect();
    let p: Vec<[f64; 2]> = (0..pa.nrows()).map(|k| [pa[[k, 0]], pa[[k, 1]]]).collect();
    release(py, p.len() * 4, move || deck_crossings_core(&p, &rng))
}

/// m a segment may lie off the other line's box and still be tried (far more than any rounding of the crossing test:
/// a segment that far off cannot meet the line inside both segments).
const DECK_X_PAD_M: f64 = 1.0;

fn deck_crossings_core(p: &[[f64; 2]], rng: &[(usize, usize)]) -> Vec<(usize, usize, f64, f64)> {
    let nl = rng.len();
    let mut boxes = Vec::with_capacity(nl);
    let mut arcs: Vec<Vec<f64>> = Vec::with_capacity(nl);
    for &(a, b) in rng {
        let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
        let mut arc = Vec::with_capacity(b - a);
        let mut acc = 0.0;
        for k in a..b {
            for c in 0..2 {
                lo[c] = lo[c].min(p[k][c]);
                hi[c] = hi[c].max(p[k][c]);
            }
            if k > a {
                acc += (p[k][0] - p[k - 1][0]).dhypot(p[k][1] - p[k - 1][1]);
            }
            arc.push(acc);
        }
        boxes.push((lo, hi));
        arcs.push(arc);
    }
    // (the lines with 2 points or more, by their boxes' west edge: each one's candidates are the lines starting west
    // of its east edge after it in that order; a NaN box meets nothing, as the comparisons below)
    let mut order: Vec<usize> = (0..nl).filter(|&i| rng[i].1 - rng[i].0 >= 2 && !boxes[i].0[0].is_nan()
                                               && !boxes[i].1[0].is_nan()).collect();
    order.sort_by(|&a, &b| boxes[a].0[0].total_cmp(&boxes[b].0[0]).then(a.cmp(&b)));
    let mut cand: Vec<Vec<usize>> = vec![Vec::new(); nl];
    for (oi, &i) in order.iter().enumerate() {
        let (alo, ahi) = boxes[i];
        for &j in &order[oi + 1..] {
            let (blo, bhi) = boxes[j];
            if blo[0] > ahi[0] {
                break;
            }
            if ahi[0] < blo[0] || bhi[0] < alo[0] || ahi[1] < blo[1] || bhi[1] < alo[1] {
                continue;
            }
            if i < j { cand[i].push(j); } else { cand[j].push(i); }
        }
    }
    let seg_near = |a: usize, b: usize, lo: [f64; 2], hi: [f64; 2]| -> Vec<usize> {
        (0..(b - a - 1)).filter(|&q| {
            let (x0, y0, x1, y1) = (p[a + q][0], p[a + q][1], p[a + q + 1][0], p[a + q + 1][1]);
            !(x0.max(x1) < lo[0] - DECK_X_PAD_M || x0.min(x1) > hi[0] + DECK_X_PAD_M
              || y0.max(y1) < lo[1] - DECK_X_PAD_M || y0.min(y1) > hi[1] + DECK_X_PAD_M)
        }).collect()
    };
    let mut out = Vec::new();
    for i in 0..nl {
        if cand[i].is_empty() {
            continue;
        }
        cand[i].sort_unstable();
        let (ai, bi) = rng[i];
        for &j in &cand[i] {
            let (aj, bj) = rng[j];
            let (si_end, sj_end) = (arcs[i][bi - ai - 1], arcs[j][bj - aj - 1]);
            let ks = seg_near(ai, bi, boxes[j].0, boxes[j].1);
            if ks.is_empty() {
                continue;
            }
            for q in seg_near(aj, bj, boxes[i].0, boxes[i].1) {
                let (ax, ay) = (p[aj + q][0], p[aj + q][1]);
                let (d0, d1) = (p[aj + q + 1][0] - ax, p[aj + q + 1][1] - ay);
                for &k in &ks {
                    let (px, py) = (p[ai + k][0], p[ai + k][1]);
                    let (r0, r1) = (p[ai + k + 1][0] - px, p[ai + k + 1][1] - py);
                    let den = r0 * d1 - r1 * d0;
                    if den.abs() <= 1e-12 {
                        continue;
                    }
                    let (ap0, ap1) = (ax - px, ay - py);
                    let t = (ap0 * d1 - ap1 * d0) / den;
                    let u = (ap0 * r1 - ap1 * r0) / den;
                    if t > 1e-6 && t < 1.0 - 1e-6 && u > 1e-6 && u < 1.0 - 1e-6 {
                        let si = arcs[i][k] + t * (arcs[i][k + 1] - arcs[i][k]);
                        let sj = arcs[j][q] + u * (arcs[j][q + 1] - arcs[j][q]);
                        if si.min(si_end - si).min(sj).min(sj_end - sj) > 1.0 {
                            out.push((i, j, si, sj));
                        }
                    }
                }
            }
        }
    }
    out
}

/// One point in a polygon (n, >=2), even-odd, as islands._inside / buildings._inside.
#[pyfunction]
fn point_inside(poly: PyReadonlyArray2<f64>, x: f64, y: f64) -> bool {
    inside_view(&poly.as_array(), x, y)
}

/// buildings.road_through: metres of the polylines (pts (n, 2) one after another, starts (L + 1,)) inside the ring,
/// each segment sampled at the middles of max(1, floor(len / step)) equal pieces: the Python loop's float64 sums, in
/// its order (the buildings' largest cost in a city road tile, 2026-10-25).
#[pyfunction]
fn road_through(py: Python<'_>, ring: PyReadonlyArray2<f64>, pts: PyReadonlyArray2<f64>,
                starts: PyReadonlyArray1<i64>, step: f64) -> f64 {
    let (r, p, st) = (ring.as_array(), pts.as_array(), starts.as_array());
    py.detach(|| {
        let mut total = 0.0f64;
        for l in 0..st.len().saturating_sub(1) {
            let (i0, i1) = (st[l] as usize, st[l + 1] as usize);
            for i in i0..i1.saturating_sub(1) {
                let (px, py_) = (p[[i, 0]], p[[i, 1]]);
                let (dx, dy) = (p[[i + 1, 0]] - px, p[[i + 1, 1]] - py_);
                let len = dx.dhypot(dy);
                let k = ((len / step) as i64).max(1);
                let kf = k as f64;
                for j in 0..k {
                    let t = (j as f64 + 0.5) / kf;
                    if inside_view(&r, px + dx * t, py_ + dy * t) {
                        total += len / kf;
                    }
                }
            }
        }
        total
    })
}

fn inside_view(p: &numpy::ndarray::ArrayView2<f64>, x: f64, y: f64) -> bool {
    let n = p.nrows();
    if n == 0 {
        return false;
    }
    let mut c = false;
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi, xj, yj) = (p[[i, 0]], p[[i, 1]], p[[j, 0]], p[[j, 1]]);
        if (yi > y) != (yj > y) {
            let dy = if yj - yi == 0.0 { 1e-12 } else { yj - yi };
            if x < (xj - xi) * (y - yi) / dy + xi {
                c = !c;
            }
        }
        j = i;
    }
    c
}

/// geodesy.EnuFrame.geodetic_to_enu's maths for one point (lat, lon degrees, h m): WGS84 to ECEF, then into the frame
/// (origin (3,) ECEF, rot (3, 3) rows E, N, U). The one copy every entry below uses (their numbers the same).
#[inline]
fn g2e_one(lat: f64, lon: f64, hv: f64, o: &[f64; 3], r: &[[f64; 3]; 3]) -> (f64, f64, f64) {
    const A: f64 = 6378137.0;
    const F: f64 = 1.0 / 298.257223563;
    const E2: f64 = F * (2.0 - F);
    let (phi, lam) = (lat.to_radians(), lon.to_radians());
    let (sl, cl) = (phi.dsin(), phi.dcos());
    let nr = A / (1.0 - E2 * sl * sl).sqrt();
    let rr = (nr + hv) * cl;
    let x = rr * lam.dcos() - o[0];
    let y = rr * lam.dsin() - o[1];
    let z = (nr * (1.0 - E2) + hv) * sl - o[2];
    (r[0][0] * x + r[0][1] * y + r[0][2] * z, r[1][0] * x + r[1][1] * y + r[1][2] * z,
     r[2][0] * x + r[2][1] * y + r[2][2] * z)
}

/// geodesy.EnuFrame.enu_to_geodetic's maths for one point: ENU (e, n, u) -> ECEF through the frame -> (lat, lon, h)
/// by Heikkinen's closed form (the polar axis included).
#[inline]
fn e2g_one(ev: f64, nv: f64, uv: f64, o: &[f64; 3], r: &[[f64; 3]; 3]) -> (f64, f64, f64) {
    const A: f64 = 6378137.0;
    const F: f64 = 1.0 / 298.257223563;
    const B: f64 = A * (1.0 - F);
    const E2: f64 = F * (2.0 - F);
    const EP2: f64 = E2 / (1.0 - E2);
    let x = o[0] + r[0][0] * ev + r[1][0] * nv + r[2][0] * uv;
    let y = o[1] + r[0][1] * ev + r[1][1] * nv + r[2][1] * uv;
    let z = o[2] + r[0][2] * ev + r[1][2] * nv + r[2][2] * uv;
    let p2 = x * x + y * y;
    let p = p2.sqrt();
    let z2 = z * z;
    let (la, h);
    if p < 1e-6 {
        la = if z >= 0.0 { 90.0 } else { -90.0 };
        h = z.abs() - B;
    } else {
        let f_ = 54.0 * B * B * z2;
        let g = p2 + (1.0 - E2) * z2 - E2 * (A * A - B * B);
        let c = E2 * E2 * f_ * p2 / (g * g * g);
        let s = (1.0 + c + (c * c + 2.0 * c).sqrt()).dcbrt();
        let k = s + 1.0 + 1.0 / s;
        let pp = f_ / (3.0 * k * k * g * g);
        let q = (1.0 + 2.0 * E2 * E2 * pp).sqrt();
        let r0 = -pp * E2 * p / (1.0 + q)
            + (0.5 * A * A * (1.0 + 1.0 / q) - pp * (1.0 - E2) * z2 / (q * (1.0 + q)) - 0.5 * pp * p2).max(0.0).sqrt();
        let t = (p - E2 * r0) * (p - E2 * r0);
        let uu = (t + z2).sqrt();
        let vv = (t + (1.0 - E2) * z2).sqrt();
        let z0 = B * B * z / (A * vv);
        h = uu * (1.0 - B * B / (A * vv));
        la = (z + EP2 * z0).datan2(p).to_degrees();
    }
    (la, y.datan2(x).to_degrees(), h)
}

fn frame_of(origin: &PyReadonlyArray1<'_, f64>, rot: &PyReadonlyArray2<'_, f64>) -> PyResult<([f64; 3], [[f64; 3]; 3])> {
    let (o, r) = (origin.as_array(), rot.as_array());
    if o.len() < 3 || r.nrows() < 3 || r.ncols() < 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("a frame: origin (3,), rot (3, 3)"));
    }
    Ok(([o[0], o[1], o[2]], [[r[[0, 0]], r[[0, 1]], r[[0, 2]]], [r[[1, 0]], r[[1, 1]], r[[1, 2]]],
                             [r[[2, 0]], r[[2, 1]], r[[2, 2]]]]))
}

type Three<'py> = (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>);

/// (x, y, z) of every point i by one(a[i], b[i], c(i)), the GIL let go for long lists.
fn three<'py, C, O>(py: Python<'py>, a: numpy::ndarray::ArrayView1<f64>, b: numpy::ndarray::ArrayView1<f64>, c: C,
                    cost: usize, one: O) -> Three<'py>
where
    C: Fn(usize) -> f64 + Sync,
    O: Fn(f64, f64, f64) -> (f64, f64, f64) + Sync,
{
    let n = a.len();
    let (x, y, z) = release(py, n * cost, || {
        let (mut x, mut y, mut z) = (Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n));
        for i in 0..n {
            let v = one(a[i], b[i], c(i));
            x.push(v.0);
            y.push(v.1);
            z.push(v.2);
        }
        (x, y, z)
    });
    (x.into_pyarray(py), y.into_pyarray(py), z.into_pyarray(py))
}

/// geodesy.EnuFrame.geodetic_to_enu for 1-D lat, lon, h (degrees, metres): WGS84 to ECEF, then into the frame
/// (origin (3,) ECEF, rot (3, 3) rows E, N, U). -> (e, n, u).
#[pyfunction]
fn geodetic_to_enu<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>,
                        h: PyReadonlyArray1<'py, f64>, origin: PyReadonlyArray1<'py, f64>,
                        rot: PyReadonlyArray2<'py, f64>) -> PyResult<Three<'py>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let (la, lo, hh) = (lat.as_array(), lon.as_array(), h.as_array());
    if lo.len() != la.len() || hh.len() != la.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("geodetic_to_enu: arrays of different lengths"));
    }
    Ok(three(py, la, lo, |i| hh[i], 40, |a, b, c| g2e_one(a, b, c, &o, &r)))
}

/// geodetic_to_enu with one height for every point (geodesy._rust3's common call: the same numbers, no array of
/// heights made and broadcast for it).
#[pyfunction]
fn geodetic_to_enu_c<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>, h: f64,
                          origin: PyReadonlyArray1<'py, f64>, rot: PyReadonlyArray2<'py, f64>)
                          -> PyResult<Three<'py>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let (la, lo) = (lat.as_array(), lon.as_array());
    if lo.len() != la.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("geodetic_to_enu_c: arrays of different lengths"));
    }
    Ok(three(py, la, lo, |_| h, 40, |a, b, c| g2e_one(a, b, c, &o, &r)))
}

/// geodesy.EnuFrame.enu_to_geodetic for point lists: ENU (e, n, u) -> ECEF through the frame (origin, rot rows =
/// E, N, U in ECEF) -> (lat, lon, h) by Heikkinen's closed form, the same float64 maths as geodesy.ecef_to_geodetic
/// (the polar axis included), without the GIL. The ground-ahead / far-tile threads made many small numpy calls.
#[pyfunction]
fn enu_to_geodetic<'py>(py: Python<'py>, e: PyReadonlyArray1<'py, f64>, n: PyReadonlyArray1<'py, f64>,
                        u: PyReadonlyArray1<'py, f64>, origin: PyReadonlyArray1<'py, f64>,
                        rot: PyReadonlyArray2<'py, f64>) -> PyResult<Three<'py>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let (ea, na, ua) = (e.as_array(), n.as_array(), u.as_array());
    if na.len() != ea.len() || ua.len() != ea.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("enu_to_geodetic: arrays of different lengths"));
    }
    Ok(three(py, ea, na, |i| ua[i], 60, |a, b, c| e2g_one(a, b, c, &o, &r)))
}

/// enu_to_geodetic with one up value for every point (geodesy._rust3's common call).
#[pyfunction]
fn enu_to_geodetic_c<'py>(py: Python<'py>, e: PyReadonlyArray1<'py, f64>, n: PyReadonlyArray1<'py, f64>, u: f64,
                          origin: PyReadonlyArray1<'py, f64>, rot: PyReadonlyArray2<'py, f64>)
                          -> PyResult<Three<'py>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let (ea, na) = (e.as_array(), n.as_array());
    if na.len() != ea.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("enu_to_geodetic_c: arrays of different lengths"));
    }
    Ok(three(py, ea, na, |_| u, 60, |a, b, c| e2g_one(a, b, c, &o, &r)))
}

/// mapgeom.Features.xy_in's first half: the WGS84 ECEF (n, 3) of lon/lat points (ll (n, 2), h = 0), kept per layer;
/// ecef_to_frame turns it into any frame's (e, n) with the numbers geodetic_to_enu gives (its very operations: the
/// origin subtracted from the same products). A cell's roads layer is read in each of its neighbours' frames
/// (gradesep: nine), each time with its trigonometry again.
#[pyfunction]
fn lonlat_to_ecef<'py>(py: Python<'py>, ll: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    const A: f64 = 6378137.0;
    const F: f64 = 1.0 / 298.257223563;
    const E2: f64 = F * (2.0 - F);
    let p = ll.as_array();
    let n = p.nrows();
    if n > 0 && p.ncols() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("lonlat_to_ecef: (n, 2) lon/lat"));
    }
    let out = release(py, n * 40, || {
        let mut out = Vec::with_capacity(n * 3);
        for i in 0..n {
            // (g2e_one's first half with h = 0)
            let hv = 0.0f64;
            let (phi, lam) = (p[[i, 1]].to_radians(), p[[i, 0]].to_radians());
            let (sl, cl) = (phi.dsin(), phi.dcos());
            let nr = A / (1.0 - E2 * sl * sl).sqrt();
            let rr = (nr + hv) * cl;
            out.push(rr * lam.dcos());
            out.push(rr * lam.dsin());
            out.push((nr * (1.0 - E2) + hv) * sl);
        }
        out
    });
    let arr = numpy::ndarray::Array2::from_shape_vec((n, 3), out)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(arr.into_pyarray(py))
}

/// (n, 2) east / north in the frame (origin, rot) of ECEF points (lonlat_to_ecef's): geodetic_to_enu's last step.
#[pyfunction]
fn ecef_to_frame<'py>(py: Python<'py>, xyz: PyReadonlyArray2<'py, f64>, origin: PyReadonlyArray1<'py, f64>,
                      rot: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let p = xyz.as_array();
    let n = p.nrows();
    if n > 0 && p.ncols() < 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("ecef_to_frame: (n, 3) ECEF"));
    }
    let out = release(py, n * 6, || {
        let mut out = Vec::with_capacity(n * 2);
        for i in 0..n {
            let x = p[[i, 0]] - o[0];
            let y = p[[i, 1]] - o[1];
            let z = p[[i, 2]] - o[2];
            out.push(r[0][0] * x + r[0][1] * y + r[0][2] * z);
            out.push(r[1][0] * x + r[1][1] * y + r[1][2] * z);
        }
        out
    });
    let arr = numpy::ndarray::Array2::from_shape_vec((n, 2), out)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(arr.into_pyarray(py))
}

const RINGS_CHUNK_PTS: usize = 1 << 16;    // points enu_rings / enu_bounds copy out of NumPy at a time (1 MB)

/// The rings' views (k, >= 2) of lon, lat, ...
fn ring_views<'a>(rings: &'a [PyReadonlyArray2<'_, f64>], what: &str)
                  -> PyResult<Vec<numpy::ndarray::ArrayView2<'a, f64>>> {
    let views: Vec<_> = rings.iter().map(|r| r.as_array()).collect();
    if views.iter().any(|v| v.ncols() < 2) {
        return Err(pyo3::exceptions::PyValueError::new_err(format!("{what}: rings (k, >= 2) of lon, lat")));
    }
    Ok(views)
}

/// The end of the chunk of rings from a: as many whole rings as stay within RINGS_CHUNK_PTS points together, at least
/// one (a longer ring alone: its copy as large as its own array).
fn ring_chunk(views: &[numpy::ndarray::ArrayView2<'_, f64>], a: usize) -> usize {
    let (mut b, mut pts) = (a, 0usize);
    while b < views.len() && (b == a || pts.saturating_add(views[b].nrows()) <= RINGS_CHUNK_PTS) {
        pts = pts.saturating_add(views[b].nrows());
        b += 1;
    }
    b
}

/// The lon/lat points (columns 0 and 1) of a chunk of rings copied out of NumPy into one list (the GIL may then be let
/// go), with each ring's start (len + 1 offsets).
fn gather_rings(views: &[numpy::ndarray::ArrayView2<'_, f64>]) -> (Vec<f64>, Vec<usize>) {
    let total: usize = views.iter().map(|v| v.nrows()).sum();
    let mut ll = Vec::with_capacity(total * 2);
    let mut off = Vec::with_capacity(views.len() + 1);
    off.push(0usize);
    for v in views {
        for i in 0..v.nrows() {
            ll.push(v[[i, 0]]);
            ll.push(v[[i, 1]]);
        }
        off.push(ll.len() / 2);
    }
    (ll, off)
}

/// mapgeom.enu_rings: each lon/lat ring [(k, >= 2)] as (k, 2) east / north in the frame (origin, rot), height 0: per
/// point geodetic_to_enu's numbers (g2e_one, as mapgeom.enu_xy gives them, column-stacked), for many rings in one call
/// (railways.crossings and the like converted ring by ring: ~434k enu_xy calls a three-place cold road tile set). The
/// points are copied out RINGS_CHUNK_PTS at a time, each chunk converted without the GIL when long.
#[pyfunction]
fn enu_rings<'py>(py: Python<'py>, rings: Vec<PyReadonlyArray2<'py, f64>>, origin: PyReadonlyArray1<'py, f64>,
                  rot: PyReadonlyArray2<'py, f64>) -> PyResult<Vec<Bound<'py, PyArray2<f64>>>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let views = ring_views(&rings, "enu_rings")?;
    let mut out = Vec::with_capacity(views.len());
    let mut a = 0;
    while a < views.len() {
        let b = ring_chunk(&views, a);
        let (ll, off) = gather_rings(&views[a..b]);
        let n = ll.len() / 2;
        let en = release(py, n * 40, || {
            let mut en = Vec::with_capacity(n * 2);
            for i in 0..n {
                let (e, nn, _) = g2e_one(ll[2 * i + 1], ll[2 * i], 0.0, &o, &r);
                en.push(e);
                en.push(nn);
            }
            en
        });
        for w in off.windows(2) {
            let arr = numpy::ndarray::Array2::from_shape_vec((w[1] - w[0], 2), en[2 * w[0]..2 * w[1]].to_vec())
                .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
            out.push(arr.into_pyarray(py));
        }
        a = b;
    }
    Ok(out)
}

/// mapgeom.enu_bounds: (len(rings), 4) east min, east max, north min, north max of each lon/lat ring in the frame
/// (origin, rot), height 0, from enu_rings' points: NumPy's min / max of them as numbers, for comparing (a NaN point
/// makes that axis' pair NaN, the canonical one; of equal +0.0 / -0.0 extremes the first; an empty ring is a
/// ValueError, as min / max of no values). roads.ChainView._todo's near test, many parts a call; chunks as enu_rings.
#[pyfunction]
fn enu_bounds<'py>(py: Python<'py>, rings: Vec<PyReadonlyArray2<'py, f64>>, origin: PyReadonlyArray1<'py, f64>,
                   rot: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (o, r) = frame_of(&origin, &rot)?;
    let views = ring_views(&rings, "enu_bounds")?;
    if views.iter().any(|v| v.nrows() == 0) {
        return Err(pyo3::exceptions::PyValueError::new_err("enu_bounds: an empty ring (no min / max)"));
    }
    let mut out = Vec::with_capacity(views.len() * 4);
    let mut a = 0;
    while a < views.len() {
        let b = ring_chunk(&views, a);
        let (ll, off) = gather_rings(&views[a..b]);
        let n = ll.len() / 2;
        let got = release(py, n * 40, || {
            let mut got = Vec::with_capacity((off.len() - 1) * 4);
            for w in off.windows(2) {
                let (mut e0, mut e1, mut n0, mut n1) = (0.0f64, 0.0f64, 0.0f64, 0.0f64);
                let (mut nan_e, mut nan_n) = (false, false);
                for i in w[0]..w[1] {
                    let (e, nn, _) = g2e_one(ll[2 * i + 1], ll[2 * i], 0.0, &o, &r);
                    if i == w[0] {
                        (e0, e1, n0, n1) = (e, e, nn, nn);
                    } else {
                        if e < e0 { e0 = e; }
                        if e > e1 { e1 = e; }
                        if nn < n0 { n0 = nn; }
                        if nn > n1 { n1 = nn; }
                    }
                    nan_e |= e.is_nan();
                    nan_n |= nn.is_nan();
                }
                if nan_e { (e0, e1) = (f64::NAN, f64::NAN); }
                if nan_n { (n0, n1) = (f64::NAN, f64::NAN); }
                got.extend_from_slice(&[e0, e1, n0, n1]);
            }
            got
        });
        out.extend_from_slice(&got);
        a = b;
    }
    let arr = numpy::ndarray::Array2::from_shape_vec((views.len(), 4), out)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(arr.into_pyarray(py))
}

/// (n, 4) segments x0 y0 x1 y1 (segs, in the frame (o1, r1)) in the frame (o2, r2) at the ground: each point through
/// enu_to_geodetic (up 0) and back by geodetic_to_enu (height 0) with those kernels' very operations, one pass, no
/// GIL (roadwidth.RoadWidths._near_walls: a cell's walls in a neighbour's frame, two conversion calls and their
/// arrays per set of cells; ~1.2 % of a cold Manhattan road tile build, 2026-11-10).
#[pyfunction]
fn reframe_segs<'py>(py: Python<'py>, segs: PyReadonlyArray2<'py, f64>, o1: PyReadonlyArray1<'py, f64>,
                     r1: PyReadonlyArray2<'py, f64>, o2: PyReadonlyArray1<'py, f64>, r2: PyReadonlyArray2<'py, f64>)
                     -> PyResult<Bound<'py, PyArray2<f64>>> {
    let (oa, ra) = frame_of(&o1, &r1)?;
    let (ob, rb) = frame_of(&o2, &r2)?;
    let s = segs.as_array();
    let n = s.nrows();
    if n > 0 && s.ncols() != 4 {
        return Err(pyo3::exceptions::PyValueError::new_err("reframe_segs: (n, 4) segments"));
    }
    let flat: Vec<f64> = s.iter().copied().collect();
    let out = release(py, n * 200, move || {
        let conv = |x: f64, y: f64| {
            let (la, lo, _) = e2g_one(x, y, 0.0, &oa, &ra);
            let (e, nn, _) = g2e_one(la, lo, 0.0, &ob, &rb);
            (e, nn)
        };
        let mut out = Vec::with_capacity(n * 4);
        // (a ring's walls follow each other: a segment's start is the one before's end, the same bits, converted once)
        let mut prev: Option<([u64; 2], (f64, f64))> = None;
        for s in flat.chunks_exact(4) {
            let k0 = [s[0].to_bits(), s[1].to_bits()];
            let a = match prev {
                Some((k, v)) if k == k0 => v,
                _ => conv(s[0], s[1]),
            };
            let b = conv(s[2], s[3]);
            prev = Some(([s[2].to_bits(), s[3].to_bits()], b));
            out.extend_from_slice(&[a.0, a.1, b.0, b.1]);
        }
        out
    });
    let arr = numpy::ndarray::Array2::from_shape_vec((n, 4), out)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    Ok(arr.into_pyarray(py))
}

/// roads.cut_outside's test: which points (n, 2) lie within half width hw[j] of a segment of blocker j. segs (m, 4)
/// ax ay bx by of all blockers one after another, starts (B + 1,) where each blocker's begin, hw (B,).
#[pyfunction]
fn inside_blockers<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, segs: PyReadonlyArray2<'py, f64>,
                        starts: PyReadonlyArray1<'py, i64>, hw: PyReadonlyArray1<'py, f64>)
                        -> Bound<'py, PyArray1<bool>> {
    let p = pts.as_array();
    let sg = segs.as_array();
    let st = starts.as_array();
    let h = hw.as_array();
    let n = p.nrows();
    let nb = h.len();
    let mut boxes = Vec::with_capacity(nb);
    for b in 0..nb {
        let (s0, s1) = (st[b] as usize, st[b + 1] as usize);
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for k in s0..s1 {
            x0 = x0.min(sg[[k, 0]]).min(sg[[k, 2]]);
            x1 = x1.max(sg[[k, 0]]).max(sg[[k, 2]]);
            y0 = y0.min(sg[[k, 1]]).min(sg[[k, 3]]);
            y1 = y1.max(sg[[k, 1]]).max(sg[[k, 3]]);
        }
        boxes.push((x0 - h[b], y0 - h[b], x1 + h[b], y1 + h[b]));
    }
    let mut out = vec![false; n];
    for i in 0..n {
        let (x, y) = (p[[i, 0]], p[[i, 1]]);
        'blk: for b in 0..nb {
            let (bx0, by0, bx1, by1) = boxes[b];
            if x < bx0 || x > bx1 || y < by0 || y > by1 {
                continue;
            }
            for k in (st[b] as usize)..(st[b + 1] as usize) {
                let (ax, ay) = (sg[[k, 0]], sg[[k, 1]]);
                let (dx, dy) = (sg[[k, 2]] - ax, sg[[k, 3]] - ay);
                let l2 = (dx * dx + dy * dy).max(1e-12);
                let t = (((x - ax) * dx + (y - ay) * dy) / l2).clamp(0.0, 1.0);
                if (x - (ax + t * dx)).dhypot(y - (ay + t * dy)) < h[b] {
                    out[i] = true;
                    break 'blk;
                }
            }
        }
    }
    out.into_pyarray(py)
}

/// roads.densify: nodes added so no two are more than spacing apart in xy (columns beyond x, y interpolated too).
#[pyfunction]
fn densify<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, spacing: f64) -> Bound<'py, PyArray2<f64>> {
    let p = pts.as_array();
    let (k, c) = (p.nrows(), p.ncols());
    let mut out: Vec<f64> = Vec::with_capacity(k * c * 2);
    if k > 0 {
        out.extend(p.row(0).iter());
    }
    for i in 0..k.saturating_sub(1) {
        let (a, b) = (p.row(i), p.row(i + 1));
        let n = ((b[0] - a[0]).dhypot(b[1] - a[1]) / spacing).ceil() as i64;
        for s in 1..n {
            let f = s as f64 / n as f64;
            for j in 0..c {
                out.push(a[j] + (b[j] - a[j]) * f);
            }
        }
        out.extend(b.iter());
    }
    let rows = out.len() / c.max(1);
    numpy::ndarray::Array2::from_shape_vec((rows, c), out).unwrap().into_pyarray(py)
}

/// roadwidth.Walls.rays for one ray: the distance to the first wall from (px, py) along unit (dx, dy) within
/// reach, or NaN. keys / first / counts / seg_of: the Walls bucket index, segs (m, 4).
fn wall_ray<T: Copy + Into<f64>>(keys: &[i64], first: &[i64], counts: &[i64], seg_of: &[i64],
                                  segs: &numpy::ndarray::ArrayView2<T>, bucket: f64, px: f64, py: f64, dx: f64, dy: f64,
                                  reach: f64) -> f64 {
    let (qx, qy) = (px + dx * reach, py + dy * reach);
    let bx0 = (px.min(qx) / bucket).floor() as i64;
    let bx1 = (px.max(qx) / bucket).floor() as i64;
    let by0 = (py.min(qy) / bucket).floor() as i64;
    let by1 = (py.max(qy) / bucket).floor() as i64;
    let mut best = f64::INFINITY;
    for by in by0..=by1 {
        for bx in bx0..=bx1 {
            let key = (bx + (1i64 << 30)) * (1i64 << 31) + (by + (1i64 << 30));
            let Ok(i) = keys.binary_search(&key) else { continue };
            for j in first[i]..first[i] + counts[i] {
                let sgi = seg_of[j as usize] as usize;
                // (float32 walls widened as read: exactly the float64 numbers the arithmetic used before)
                let (ax, ay): (f64, f64) = (segs[[sgi, 0]].into(), segs[[sgi, 1]].into());
                let (ex, ey) = (Into::<f64>::into(segs[[sgi, 2]]) - ax, Into::<f64>::into(segs[[sgi, 3]]) - ay);
                let den = dx * ey - dy * ex;
                if den.abs() <= 1e-12 {
                    continue;
                }
                let (wx, wy) = (ax - px, ay - py);
                let t = (wx * ey - wy * ex) / den;
                let u = (wx * dy - wy * dx) / den;
                if t > 0.0 && t <= reach && u >= 0.0 && u <= 1.0 && t < best {
                    best = t;
                }
            }
        }
    }
    if best.is_finite() { best } else { f64::NAN }
}

/// roadwidth.Walls.rays for many rays (wall_ray each: the first wall's distance within reach, NaN where none): p, d
/// (n, 2) the rays' starts and unit directions; keys / first / counts / seg_of / segs the Walls' bucket index.
#[allow(clippy::too_many_arguments)]
fn walls_rays_any<'py, T: Copy + Into<f64> + numpy::Element>(
        py: Python<'py>, p: PyReadonlyArray2<'py, f64>, d: PyReadonlyArray2<'py, f64>, keys: PyReadonlyArray1<'py, i64>,
        first: PyReadonlyArray1<'py, i64>, counts: PyReadonlyArray1<'py, i64>, seg_of: PyReadonlyArray1<'py, i64>,
        segs: PyReadonlyArray2<'py, T>, bucket: f64, reach: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (p, d) = (p.as_array(), d.as_array());
    let (Ok(keys), Ok(first), Ok(counts), Ok(seg_of)) = (keys.as_slice(), first.as_slice(), counts.as_slice(),
                                                         seg_of.as_slice()) else {
        return Err(pyo3::exceptions::PyValueError::new_err("walls_rays: the index arrays are not contiguous"));
    };
    if p.ncols() < 2 || d.ncols() < 2 || d.nrows() != p.nrows() || segs.as_array().ncols() < 4 {
        return Err(pyo3::exceptions::PyValueError::new_err("walls_rays: p, d (n, 2), segs (m, 4)"));
    }
    let sg = segs.as_array();
    let out: Vec<f64> = (0..p.nrows())
        .map(|i| wall_ray(keys, first, counts, seg_of, &sg, bucket, p[[i, 0]], p[[i, 1]], d[[i, 0]], d[[i, 1]], reach))
        .collect();
    Ok(out.into_pyarray(py))
}

/// walls_rays with float32 walls (the store's).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn walls_rays32<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, d: PyReadonlyArray2<'py, f64>,
                     keys: PyReadonlyArray1<'py, i64>, first: PyReadonlyArray1<'py, i64>,
                     counts: PyReadonlyArray1<'py, i64>, seg_of: PyReadonlyArray1<'py, i64>,
                     segs: PyReadonlyArray2<'py, f32>, bucket: f64, reach: f64)
                     -> PyResult<Bound<'py, PyArray1<f64>>> {
    walls_rays_any(py, p, d, keys, first, counts, seg_of, segs, bucket, reach)
}

/// walls_rays with float64 walls.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn walls_rays<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, d: PyReadonlyArray2<'py, f64>,
                   keys: PyReadonlyArray1<'py, i64>, first: PyReadonlyArray1<'py, i64>,
                   counts: PyReadonlyArray1<'py, i64>, seg_of: PyReadonlyArray1<'py, i64>,
                   segs: PyReadonlyArray2<'py, f64>, bucket: f64, reach: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    walls_rays_any(py, p, d, keys, first, counts, seg_of, segs, bucket, reach)
}

/// numpy.interp at x of the increasing xp, fp.
fn np_interp(x: f64, xp: &[f64], fp: &[f64]) -> f64 {
    let n = xp.len();
    if x.is_nan() {
        return x;                   // (numpy's arr_interp: a NaN x is NaN)
    }
    if x <= xp[0] {
        return fp[0];
    }
    if x >= xp[n - 1] {
        return fp[n - 1];
    }
    // the last j with xp[j] <= x
    // (a NaN in xp: ordered after x, never a panic; numpy's own search differs there, every caller's xp is finite)
    let j = match xp.binary_search_by(|v| v.partial_cmp(&x).unwrap_or(std::cmp::Ordering::Greater)) {
        Ok(mut k) => {
            while k + 1 < n && xp[k + 1] <= x {
                k += 1;
            }
            k
        }
        Err(k) => k - 1,
    };
    if j + 1 >= n {
        return fp[n - 1];
    }
    let slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j]);
    let mut r = slope * (x - xp[j]) + fp[j];
    if r.is_nan() {
        r = slope * (x - xp[j + 1]) + fp[j + 1];
        if r.is_nan() && fp[j] == fp[j + 1] {
            r = fp[j];
        }
    }
    r
}

/// numpy.percentile (linear) of sorted v at q (0..100).
fn np_percentile(v: &[f64], q: f64) -> f64 {
    let n = v.len();
    let idx = q / 100.0 * (n as f64 - 1.0);
    let lo = idx.floor() as usize;
    let hi = (lo + 1).min(n - 1);
    let g = idx - lo as f64;
    // numpy's _lerp: a + (b - a) * t, and b - (b - a) * (1 - t) where t >= 0.5
    let (a, b) = (v[lo], v[hi]);
    let d = b - a;
    if g >= 0.5 { b - d * (1.0 - g) } else { a + d * g }
}

/// roadwidth.clearance_row: the room between the building walls along a street (centreline (k, >= 2)) a carriageway
/// on its line keeps clear of: every `step` m (end_skip m kept clear of its ends: the corner houses of its junctions) a
/// ray each way to the first wall within reach; (the q-quantile of twice the nearer wall's distance: the road stays on
/// its line, so that is the room it has, none within reach no limit; the q-quantile of the wall-to-wall distance where
/// both sides have one: the street's own width), each over the sections with a wall (both walls), None where fewer than
/// min_samples or a share under `walled` of the sections have one. q in 0..1: the narrowest share q of them is left to
/// the buildings' own cut (buildings.road_clearance).
#[allow(clippy::too_many_arguments)]
fn clearance_row_any<T: Copy + Into<f64> + numpy::Element>(
        line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
        counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<T>, bucket: f64,
        step: f64, end_skip: f64, reach: f64, min_samples: usize, q: f64, walled: f64)
        -> (Option<f64>, Option<f64>) {
    let l = line.as_array();
    let k = l.nrows();
    if k < 2 {
        return (None, None);
    }
    let xs: Vec<f64> = (0..k).map(|i| l[[i, 0]]).collect();
    let ys: Vec<f64> = (0..k).map(|i| l[[i, 1]]).collect();
    let (Ok(keys), Ok(first), Ok(counts), Ok(seg_of)) = (keys.as_slice(), first.as_slice(), counts.as_slice(),
                                                         seg_of.as_slice()) else { return (None, None) };
    let sg = segs.as_array();
    clearance_core(&xs, &ys, step, end_skip, reach, min_samples, q, walled,
                   |cx, cy, dx, dy| wall_ray(keys, first, counts, seg_of, &sg, bucket, cx, cy, dx, dy, reach))
}

/// clearance_row's sections and quantiles over a centreline (xs, ys; k >= 2 points), the walls behind `ray`
/// ((px, py, dx, dy) -> the first wall's distance within reach, or NaN).
#[allow(clippy::too_many_arguments)]
pub(crate) fn clearance_core<R: Fn(f64, f64, f64, f64) -> f64>(
        xs: &[f64], ys: &[f64], step: f64, end_skip: f64, _reach: f64, min_samples: usize, q: f64, walled: f64,
        ray: R) -> (Option<f64>, Option<f64>) {
    let k = xs.len();
    if k < 2 {
        return (None, None);
    }
    let mut s = vec![0.0f64; k];
    for i in 1..k {
        s[i] = s[i - 1] + (xs[i] - xs[i - 1]).dhypot(ys[i] - ys[i - 1]);
    }
    let total = s[k - 1];
    // (a short street, a cul-de-sac between two buildings: its middle half)
    let end_skip = end_skip.min(total * 0.25);
    let step = step.min((total - 2.0 * end_skip) / 2.0).max(0.5);
    let stop = total - end_skip + 1e-9;
    let count = ((stop - end_skip) / step).ceil().max(0.0) as usize;
    let mut w = Vec::with_capacity(count);
    let mut rows = Vec::with_capacity(count);
    for i in 0..count {
        let dd = end_skip + i as f64 * step;
        let j = s.partition_point(|&v| v < dd).clamp(1, k - 1);
        let (tx, ty) = (xs[j] - xs[j - 1], ys[j] - ys[j - 1]);
        let len = tx.dhypot(ty);
        if !(len >= 1e-6) {
            continue;
        }
        let (nx, ny) = (-ty / len, tx / len);
        let (cx, cy) = (np_interp(dd, &s, xs), np_interp(dd, &s, ys));
        let a = ray(cx, cy, nx, ny);
        let b = ray(cx, cy, -nx, -ny);
        let near = match (a.is_nan(), b.is_nan()) {
            (true, true) => f64::INFINITY,
            (true, false) => b,
            (false, true) => a,
            (false, false) => a.min(b),
        };
        w.push(2.0 * near);
        rows.push(if a.is_nan() || b.is_nan() { f64::INFINITY } else { a + b });
    }
    let total_n = w.len();
    let quant = |v: Vec<f64>| {
        // (over the sections that have a wall: a long road's open stretches do not hide its village's houses)
        let mut v: Vec<f64> = v.into_iter().filter(|x| x.is_finite()).collect();
        if v.len() < min_samples.max(1) || (v.len() as f64) < walled * total_n as f64 {
            return None;
        }
        v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        Some(v[((q.clamp(0.0, 1.0) * v.len() as f64).floor() as usize).min(v.len() - 1)])
    };
    (quant(w), quant(rows))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn clearance_row32(line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
                   counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<f32>,
                   bucket: f64, step: f64, end_skip: f64, reach: f64, min_samples: usize, q: f64, walled: f64)
                   -> (Option<f64>, Option<f64>) {
    clearance_row_any(line, keys, first, counts, seg_of, segs, bucket, step, end_skip, reach, min_samples, q, walled)
}

/// clearance_row with float64 walls.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn clearance_row(line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
                 counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<f64>,
                 bucket: f64, step: f64, end_skip: f64, reach: f64, min_samples: usize, q: f64, walled: f64)
                 -> (Option<f64>, Option<f64>) {
    clearance_row_any(line, keys, first, counts, seg_of, segs, bucket, step, end_skip, reach, min_samples, q, walled)
}

/// roadwidth.measure_row: the right-of-way between the building walls of a street (centreline (k, >=2)), or None.
#[allow(clippy::too_many_arguments)]
fn measure_row_any<T: Copy + Into<f64> + numpy::Element>(
        line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
        counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<T>, bucket: f64,
        step: f64, end_skip: f64, reach: f64, min_samples: usize, walled: f64, agree: f64) -> Option<f64> {
    let l = line.as_array();
    let k = l.nrows();
    if k < 2 {
        return None;
    }
    let xs: Vec<f64> = (0..k).map(|i| l[[i, 0]]).collect();
    let ys: Vec<f64> = (0..k).map(|i| l[[i, 1]]).collect();
    let (keys, first, counts, seg_of) = (keys.as_slice().unwrap(), first.as_slice().unwrap(),
                                         counts.as_slice().unwrap(), seg_of.as_slice().unwrap());
    let sg = segs.as_array();
    measure_core(&xs, &ys, step, end_skip, min_samples, walled, agree,
                 |cx, cy, dx, dy| wall_ray(keys, first, counts, seg_of, &sg, bucket, cx, cy, dx, dy, reach))
}

/// measure_row's cross-sections, median and agreement over a centreline (xs, ys), the walls behind `ray`
/// ((px, py, dx, dy) -> the first wall's distance within reach, or NaN).
#[allow(clippy::too_many_arguments)]
pub(crate) fn measure_core<R: Fn(f64, f64, f64, f64) -> f64>(
        xs: &[f64], ys: &[f64], step: f64, end_skip: f64, min_samples: usize, walled: f64, agree: f64, ray: R)
        -> Option<f64> {
    let k = xs.len();
    if k < 2 {
        return None;
    }
    let mut s = vec![0.0f64; k];
    for i in 1..k {
        s[i] = s[i - 1] + (xs[i] - xs[i - 1]).dhypot(ys[i] - ys[i - 1]);
    }
    let total = s[k - 1];
    if total < 2.0 * end_skip + step {
        return None;
    }
    // numpy.arange(end_skip, total - end_skip + 1e-9, step)
    let stop = total - end_skip + 1e-9;
    let count = ((stop - end_skip) / step).ceil().max(0.0) as usize;
    let mut w = Vec::with_capacity(count);
    let mut n = 0usize;
    for i in 0..count {
        let dd = end_skip + i as f64 * step;
        // searchsorted(s, dd) (left), clipped to 1..k-1
        let mut j = s.partition_point(|&v| v < dd);
        j = j.clamp(1, k - 1);
        let (tx, ty) = (xs[j] - xs[j - 1], ys[j] - ys[j - 1]);
        let len = tx.dhypot(ty);
        if !(len >= 1e-6) {
            continue;
        }
        n += 1;
        let (nx, ny) = (-ty / len, tx / len);
        let (cx, cy) = (np_interp(dd, &s, xs), np_interp(dd, &s, ys));
        let a = ray(cx, cy, nx, ny);
        let b = ray(cx, cy, -nx, -ny);
        let v = a + b;
        if !v.is_nan() {
            w.push(v);
        }
    }
    if n == 0 || w.len() < min_samples || (w.len() as f64) / (n as f64) < walled {
        return None;
    }
    w.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let m = w.len();
    let med = if m % 2 == 1 { w[m / 2] } else { (w[m / 2 - 1] + w[m / 2]) / 2.0 };
    let (q1, q3) = (np_percentile(&w, 25.0), np_percentile(&w, 75.0));
    if (q3 - q1) / med > agree {
        return None;
    }
    Some(med)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn measure_row(line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
               counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<f64>,
               bucket: f64, step: f64, end_skip: f64, reach: f64, min_samples: usize, walled: f64, agree: f64)
               -> Option<f64> {
    measure_row_any(line, keys, first, counts, seg_of, segs, bucket, step, end_skip, reach, min_samples, walled, agree)
}

/// measure_row with the walls as float32 (roadwidth keeps them as the shared memory-mapped file: one copy for every
/// server process instead of a float64 copy in each).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn measure_row32(line: PyReadonlyArray2<f64>, keys: PyReadonlyArray1<i64>, first: PyReadonlyArray1<i64>,
                 counts: PyReadonlyArray1<i64>, seg_of: PyReadonlyArray1<i64>, segs: PyReadonlyArray2<f32>,
                 bucket: f64, step: f64, end_skip: f64, reach: f64, min_samples: usize, walled: f64, agree: f64)
                 -> Option<f64> {
    measure_row_any(line, keys, first, counts, seg_of, segs, bucket, step, end_skip, reach, min_samples, walled, agree)
}

/// grading.grade_points: base heights at the points (px, py) graded under the plans' segments a-b (heights za-zb,
/// core half width h, carriageway half width rh, road rid): the weights, the inverse-distance blend and the max weight
/// as the numpy code, the (segment, point) pairs in its order (segments, bucket rows, points sorted by bucket). On a
/// road's carriageway another road (past its own rh: its verge and blend) more than wall_cut above or below it does not
/// count (less and less over yield_ramp before: in height and past its rh): a street's sidewalk over a cutting dragged
/// the road in it up its wall (Munich's McGraw-Graben). Behind a
/// cutting's wall (an up cut side, wall_flat deep: under the retaining wall's top) no other road at another level counts
/// at all: the terrain's 2 m lattice drew the step as teeth in front of the wall where a street above came near it.
/// grading.bank: a road's cross slope at each vertex of its centreline xy (n, 2) (m per m toward its left; a curve
/// leaning into its turn), by the curve's radius R (its mean curvature, the turning over `stencil` m either side):
/// e = e_max x min(1, r_min / R), left out under 0.01 (a gentle bend keeps its crown), then a running mean over
/// `runoff` m (the bank comes in gradually) and faded to 0 over `fade_a` / `fade_b` m at the first / last vertex
/// (0: none; a bridge's deck or a tunnel's floor is level there). After BeamNG's Hero Road editor (its bank runoff and
/// fading) with the design-speed rule for e.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn bank_profile<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, e_max: f64, r_min: f64, stencil: f64,
                     runoff: f64, fade_a: f64, fade_b: f64) -> Bound<'py, PyArray1<f64>> {
    let xy = xy.as_array();
    let n = xy.shape()[0];
    let mut e = vec![0.0f64; n];
    if n < 3 {
        return e.into_pyarray(py);
    }
    let mut arc = vec![0.0f64; n];
    for i in 1..n {
        arc[i] = arc[i - 1] + (xy[[i, 0]] - xy[[i - 1, 0]]).dhypot(xy[[i, 1]] - xy[[i - 1, 1]]);
    }
    // the road's turning (radians) summed along it to each vertex: a map line draws a curve as straight pieces turning
    // at their vertices, ~100 m apart on a rural interstate, and a circle through points 12 m apart saw 8 % at each
    // vertex and none between, a row of bumps (I-80 in Wyoming, Discord 2026-10-28); the mean curvature over
    // `stencil` m either side spreads each vertex's turn over its pieces
    let mut turn = vec![0.0f64; n];
    for i in 1..n - 1 {
        let (ax, ay) = (xy[[i, 0]] - xy[[i - 1, 0]], xy[[i, 1]] - xy[[i - 1, 1]]);
        let (bx, by) = (xy[[i + 1, 0]] - xy[[i, 0]], xy[[i + 1, 1]] - xy[[i, 1]]);
        let d = if ax.dhypot(ay) < 1e-9 || bx.dhypot(by) < 1e-9 { 0.0 } else { (ax * by - ay * bx).datan2(ax * bx + ay * by) };
        turn[i] = turn[i - 1] + d;      // (> 0 turning left)
    }
    turn[n - 1] = turn[n - 2];
    let (mut j, mut k) = (0usize, 0usize);
    for i in 0..n {
        while j + 1 <= i && arc[i] - arc[j + 1] >= stencil { j += 1; }
        if k < i { k = i; }
        while k + 1 < n && arc[k] - arc[i] < stencil { k += 1; }
        let span = arc[k] - arc[j];
        if span < stencil { continue; }     // (a piece shorter than the window: its ends lean on nothing)
        let kappa = (turn[(k - 1).max(j)] - turn[j]) / span;     // (the vertices strictly inside)
        let rad = 1.0 / kappa.abs().max(1e-12);
        let ee = e_max * (r_min / rad).min(1.0);
        if ee >= 0.01 {
            e[i] = -kappa.signum() * ee;        // (a left turn: its left, the inside, lower)
        }
    }
    // the runoff: a running mean over `runoff` m (by arc length: the plan's vertices are evenly spaced or nearly)
    let mut out = vec![0.0f64; n];
    let half = runoff / 2.0;
    let (mut lo, mut hi, mut sum) = (0usize, 0usize, 0.0f64);
    for i in 0..n {
        while hi < n && arc[hi] - arc[i] <= half { sum += e[hi]; hi += 1; }
        while lo < hi && arc[i] - arc[lo] > half { sum -= e[lo]; lo += 1; }
        out[i] = if hi > lo { sum / (hi - lo) as f64 } else { 0.0 };
    }
    let total = arc[n - 1];
    for i in 0..n {
        let mut f = 1.0f64;
        if fade_a > 0.0 { let u = (arc[i] / fade_a).clamp(0.0, 1.0); f = f.min(u * u * (3.0 - 2.0 * u)); }
        if fade_b > 0.0 { let u = ((total - arc[i]) / fade_b).clamp(0.0, 1.0); f = f.min(u * u * (3.0 - 2.0 * u)); }
        out[i] *= f;
    }
    out.into_pyarray(py)
}

/// The grade_points arrays as gradebins takes them.
macro_rules! grade_segs {
    ($a:expr, $b:expr, $za:expr, $zb:expr, $h:expr, $rh:expr, $rid:expr, $rk:expr, $abut:expr, $cut:expr, $ba:expr,
     $bb:expr, $steep:expr, $link:expr, $abut_d:expr) => {
        gradebins::Segs { a: $a.as_array(), b: $b.as_array(), za: $za.as_array(), zb: $zb.as_array(),
                          width_delta: None, h: $h.as_array(), rh: $rh.as_array(), rid: $rid.as_array(), rk: $rk.as_array(),
                          abut: $abut.as_array(), cut: $cut.as_array(), ba: $ba.as_array(), bb: $bb.as_array(),
                          steep: $steep.as_array(), link: $link.as_array(), abut_d: $abut_d.as_array() }
    };
}

/// grading.grade_points by the reference traversal (gradebins::bucketed: segments outer, the points in BUCKET m
/// squares): the binned one's twin for the identity tests and BNE_GRADE_BINNED=off. cut (segments, 6): a cutting's
/// wall, top and top offset, left then right; ba / bb: the cross slope at each segment's ends (m per m toward its left:
/// a banked curve, grading.bank); steep: flags, gradebins::STEEP a mountain pass road's (grading.Plan.steep: its sides
/// fall to the natural ground at steep_run, from steep_t_min, between its retaining wall and its parapet),
/// gradebins::OPEN_TUNNEL a tunnel's open section (grading.Plan.open_tunnel); link: bit 0 the plan goes on
/// before it, bit 1 after it (a point past such an end takes the segment's line carried on, up to extrap m, not its
/// end height: on a grade the ends' heights blended in made a washboard of the plan's vertex step, the Stelvio
/// 2026-11-01); rk: a road's grading rank (grading.grade_rank: a lower one gives way over a higher one's core);
/// abut_d (segments, 2): along its road to a start / end abutment, NaN: none.
#[pyfunction(signature = (px, pyy, base, a, b, za, zb, h, rh, rid, rk, abut, cut, ba, bb, steep, link, extrap, lift, slope_run, t_min, t_max, steep_run, steep_t_min, blend_r, bucket, wall_cut, wall_t, wall_flat, wall_ahead, sep, sep_from, sep_full, core_fade, side_fade, sharp_step, yield_ramp, rank_fade, rank_height_fade, abut_under, abut_d, width_delta=None))]
#[allow(clippy::too_many_arguments)]
fn grade_points<'py>(py: Python<'py>, px: PyReadonlyArray1<'py, f64>, pyy: PyReadonlyArray1<'py, f64>,
                     base: PyReadonlyArray1<'py, f64>, a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>,
                     za: PyReadonlyArray1<'py, f64>, zb: PyReadonlyArray1<'py, f64>, h: PyReadonlyArray1<'py, f64>,
                     rh: PyReadonlyArray1<'py, f64>, rid: PyReadonlyArray1<'py, i64>, rk: PyReadonlyArray1<'py, i64>,
                     abut: PyReadonlyArray1<'py, u8>, cut: PyReadonlyArray2<'py, f64>,
                     ba: PyReadonlyArray1<'py, f64>, bb: PyReadonlyArray1<'py, f64>, steep: PyReadonlyArray1<'py, u8>,
                     link: PyReadonlyArray1<'py, u8>, extrap: f64,
                     lift: f64, slope_run: f64, t_min: f64, t_max: f64, steep_run: f64, steep_t_min: f64, blend_r: f64,
                     bucket: f64, wall_cut: f64, wall_t: f64, wall_flat: f64, wall_ahead: f64,
                     sep: bool, sep_from: f64, sep_full: f64, core_fade: f64, side_fade: f64, sharp_step: f64,
                     yield_ramp: f64, rank_fade: f64, rank_height_fade: f64, abut_under: f64,
                     abut_d: PyReadonlyArray2<'py, f64>, width_delta: Option<PyReadonlyArray1<'py, f64>>)
                     -> PyResult<Bound<'py, PyArray1<f64>>> {
    let prm = gradebins::Prm { extrap, lift, slope_run, t_min, t_max, steep_run, steep_t_min, blend_r, bucket, wall_cut,
                               wall_t, wall_flat, wall_ahead, sep, sep_from, sep_full, core_fade, side_fade, sharp_step,
                               yield_ramp, rank_fade, rank_height_fade, abut_under };
    let mut segs = grade_segs!(a, b, za, zb, h, rh, rid, rk, abut, cut, ba, bb, steep, link, abut_d);
    segs.width_delta = width_delta.as_ref().map(|d| d.as_array());
    if segs.width_delta.as_ref().is_some_and(|d| d.len() != segs.h.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("grade widths must match the segments"));
    }
    let (px, pyy, base) = (px.as_array(), pyy.as_array(), base.as_array());
    Ok(py.detach(|| gradebins::bucketed(px, pyy, base, &segs, &prm, None)).into_pyarray(py))
}

/// grading.grade_points (the default): grade_points' heights bit for bit by fine bins (gradebins::binned), without the
/// GIL. keep (segments,): 1 for the segments taking part (the plans whose boxes meet the points': PlanPack.near's,
/// without copying the arrays); bin_m: the fine bins' size (m).
#[pyfunction(signature = (px, pyy, base, a, b, za, zb, h, rh, rid, rk, abut, cut, ba, bb, steep, link, extrap, lift, slope_run, t_min, t_max, steep_run, steep_t_min, blend_r, bucket, wall_cut, wall_t, wall_flat, wall_ahead, sep, sep_from, sep_full, core_fade, side_fade, sharp_step, yield_ramp, rank_fade, rank_height_fade, abut_under, abut_d, keep, bin_m, width_delta=None))]
#[allow(clippy::too_many_arguments)]
fn grade_points_binned<'py>(py: Python<'py>, px: PyReadonlyArray1<'py, f64>, pyy: PyReadonlyArray1<'py, f64>,
                            base: PyReadonlyArray1<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                            b: PyReadonlyArray2<'py, f64>, za: PyReadonlyArray1<'py, f64>,
                            zb: PyReadonlyArray1<'py, f64>, h: PyReadonlyArray1<'py, f64>,
                            rh: PyReadonlyArray1<'py, f64>, rid: PyReadonlyArray1<'py, i64>,
                            rk: PyReadonlyArray1<'py, i64>, abut: PyReadonlyArray1<'py, u8>,
                            cut: PyReadonlyArray2<'py, f64>, ba: PyReadonlyArray1<'py, f64>,
                            bb: PyReadonlyArray1<'py, f64>, steep: PyReadonlyArray1<'py, u8>,
                            link: PyReadonlyArray1<'py, u8>, extrap: f64,
                            lift: f64, slope_run: f64, t_min: f64, t_max: f64, steep_run: f64, steep_t_min: f64,
                            blend_r: f64, bucket: f64, wall_cut: f64, wall_t: f64, wall_flat: f64, wall_ahead: f64,
                            sep: bool, sep_from: f64, sep_full: f64, core_fade: f64, side_fade: f64, sharp_step: f64,
                            yield_ramp: f64, rank_fade: f64, rank_height_fade: f64, abut_under: f64,
                            abut_d: PyReadonlyArray2<'py, f64>, keep: PyReadonlyArray1<'py, u8>, bin_m: f64,
                            width_delta: Option<PyReadonlyArray1<'py, f64>>)
                            -> PyResult<Bound<'py, PyArray1<f64>>> {
    let prm = gradebins::Prm { extrap, lift, slope_run, t_min, t_max, steep_run, steep_t_min, blend_r, bucket, wall_cut,
                               wall_t, wall_flat, wall_ahead, sep, sep_from, sep_full, core_fade, side_fade, sharp_step,
                               yield_ramp, rank_fade, rank_height_fade, abut_under };
    let mut segs = grade_segs!(a, b, za, zb, h, rh, rid, rk, abut, cut, ba, bb, steep, link, abut_d);
    segs.width_delta = width_delta.as_ref().map(|d| d.as_array());
    if segs.width_delta.as_ref().is_some_and(|d| d.len() != segs.h.len()) {
        return Err(pyo3::exceptions::PyValueError::new_err("grade widths must match the segments"));
    }
    let keep = keep.as_array();
    if keep.len() != segs.h.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("grade_points_binned: keep is not one per segment"));
    }
    let (px, pyy, base) = (px.as_array(), pyy.as_array(), base.as_array());
    let out = py.detach(|| {
        let kv: Vec<bool> = keep.iter().map(|&k| k != 0).collect();
        gradebins::binned(px, pyy, base, &segs, &prm, Some(&kv), bin_m)
    });
    Ok(out.into_pyarray(py))
}

/// grading.batter_params' probes (batter::probes): each segment's left then right side, its middle + normal * (h +
/// offs[k]); each side's ray start (its core's edge at its middle) and unit direction. (pts (n * 2 * K, 2), origins
/// (n * 2, 2), dirs (n * 2, 2))
#[pyfunction]
fn batter_probes<'py>(py: Python<'py>, a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>,
                      h: PyReadonlyArray1<'py, f64>, offs: PyReadonlyArray1<'py, f64>)
                      -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>)> {
    let (a, b, h) = (a.as_array(), b.as_array(), h.as_array());
    if a.nrows() != h.len() || b.nrows() != h.len() || a.ncols() < 2 || b.ncols() < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_probes: a, b, h disagree"));
    }
    let offs: Vec<f64> = offs.as_array().iter().copied().collect();
    let (pts, org, dir) = batter::probes(a, b, h, &offs);
    let n = h.len();
    Ok((numpy::ndarray::Array2::from_shape_vec((n * 2 * offs.len(), 2), pts).unwrap().into_pyarray(py),
        numpy::ndarray::Array2::from_shape_vec((n * 2, 2), org).unwrap().into_pyarray(py),
        numpy::ndarray::Array2::from_shape_vec((n * 2, 2), dir).unwrap().into_pyarray(py)))
}

/// grading.batter_params (batter::params): each segment side's batter slope m and reach r past its core at its ends
/// ((n, 4): left, right at a, then at b) and flags (batter::OLD: today's grading there, (n, 2)), from the natural ground at batter_probes' points (nat) and the
/// distance from each side's core edge to the first building (bld (n * 2,), inf: none). prm: [l0, crest, s_lo, s_up,
/// b_rural, b_urban, b_steep, m_max, r_max, r_pad, urban_m, bld_gap, dm, dr, gap_n, run_n, fit_k, fit_add,
/// dil_n].
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn batter_params<'py>(py: Python<'py>, za: PyReadonlyArray1<'py, f64>, zb: PyReadonlyArray1<'py, f64>,
                      rk: PyReadonlyArray1<'py, i64>, rid: PyReadonlyArray1<'py, i64>,
                      abut: PyReadonlyArray1<'py, u8>,
                      st: PyReadonlyArray1<'py, u8>, cut: PyReadonlyArray2<'py, f64>, of: PyReadonlyArray1<'py, i64>,
                      nat: PyReadonlyArray1<'py, f64>, bld: PyReadonlyArray1<'py, f64>,
                      offs: PyReadonlyArray1<'py, f64>,
                      prm: Vec<f64>)
                      -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<u8>>)> {
    let (za, zb, rk, rid, abut, st, cut, of) = (za.as_array(), zb.as_array(), rk.as_array(), rid.as_array(),
                                                abut.as_array(), st.as_array(), cut.as_array(), of.as_array());
    let n = za.len();
    let offs: Vec<f64> = offs.as_array().iter().copied().collect();
    let (nat, bld) = (nat.as_array(), bld.as_array());
    if zb.len() != n || rk.len() != n || rid.len() != n || abut.len() != n || st.len() != n || of.len() != n
        || cut.nrows() != n
        || cut.ncols() < 6 || nat.len() != n * 2 * offs.len() || bld.len() != n * 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_params: the arrays disagree"));
    }
    if prm.len() != 19 {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_params: prm is not 19 values"));
    }
    let p = batter::ParamPrm { l0: prm[0], crest: prm[1], s_lo: prm[2], s_up: prm[3], b_rural: prm[4],
                               b_urban: prm[5], b_steep: prm[6], m_max: prm[7], r_max: prm[8], r_pad: prm[9],
                               urban_m: prm[10], bld_gap: prm[11], dm: prm[12], dr: prm[13],
                               gap_n: prm[14].max(0.0) as usize, run_n: prm[15].max(0.0) as usize,
                               fit_k: prm[16], fit_add: prm[17], dil_n: prm[18].max(0.0) as usize };
    let natv: Vec<f64> = nat.iter().copied().collect();
    let bldv: Vec<f64> = bld.iter().copied().collect();
    let (m, r, fl) = py.detach(|| batter::params(za, zb, rk, rid, abut, st, cut, of, &natv, &bldv, &offs, &p));
    Ok((numpy::ndarray::Array2::from_shape_vec((n, 4), m).unwrap().into_pyarray(py),
        numpy::ndarray::Array2::from_shape_vec((n, 4), r).unwrap().into_pyarray(py),
        numpy::ndarray::Array2::from_shape_vec((n, 2), fl).unwrap().into_pyarray(py)))
}

/// grading.grade_points' vanilla slopes (batter::apply, BNE_BATTER=vanilla): the heights at the points from their
/// natural base and today's graded g0, the corridor of each segment side (batter_params' m, r, fl) outside the cores.
/// prm: (l0, crest, s_lo, s_up, close_t, close_k, smooth_k, core_blend, old_reach, old_fade, lift, bin_m).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn batter_apply<'py>(py: Python<'py>, px: PyReadonlyArray1<'py, f64>, pyy: PyReadonlyArray1<'py, f64>,
                     base: PyReadonlyArray1<'py, f64>, g0: PyReadonlyArray1<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                     b: PyReadonlyArray2<'py, f64>, za: PyReadonlyArray1<'py, f64>, zb: PyReadonlyArray1<'py, f64>,
                     h: PyReadonlyArray1<'py, f64>, rh: PyReadonlyArray1<'py, f64>, ba: PyReadonlyArray1<'py, f64>,
                     bb: PyReadonlyArray1<'py, f64>, m: PyReadonlyArray2<'py, f64>, r: PyReadonlyArray2<'py, f64>,
                     fl: PyReadonlyArray2<'py, u8>, nb: PyReadonlyArray2<'py, i64>,
                     prm: (f64, f64, f64, f64, f64, f64, f64, f64, f64, f64, f64, f64))
                     -> PyResult<Bound<'py, PyArray1<f64>>> {
    let s = batter::Segs { width_delta: None, a: a.as_array(), b: b.as_array(), za: za.as_array(), zb: zb.as_array(), h: h.as_array(),
                           rh: rh.as_array(), ba: ba.as_array(), bb: bb.as_array(), m: m.as_array(),
                           r: r.as_array(), fl: fl.as_array(), nb: nb.as_array() };
    let n = s.h.len();
    if s.a.nrows() != n || s.b.nrows() != n || s.a.ncols() < 2 || s.b.ncols() < 2 || s.za.len() != n
        || s.zb.len() != n || s.rh.len() != n || s.ba.len() != n || s.bb.len() != n || s.m.dim() != (n, 4)
        || s.r.dim() != (n, 4) || s.fl.dim() != (n, 2) || s.nb.dim() != (n, 2)
        || s.nb.iter().any(|&v| v < -1 || v >= 2 * n as i64) {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_apply: the segment arrays disagree"));
    }
    let (px, pyy, base, g0) = (px.as_array(), pyy.as_array(), base.as_array(), g0.as_array());
    if pyy.len() != px.len() || base.len() != px.len() || g0.len() != px.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_apply: the point arrays disagree"));
    }
    let p = batter::ApplyPrm { l0: prm.0, crest: prm.1, s_lo: prm.2, s_up: prm.3, close_t: prm.4, close_k: prm.5,
                               smooth_k: prm.6, core_blend: prm.7, old_reach: prm.8, old_fade: prm.9, lift: prm.10,
                               bin_m: prm.11 };
    let out = py.detach(|| batter::apply(px, pyy, base, g0, &s, &p));
    Ok(out.into_pyarray(py))
}

/// batter_apply without today's grading (batter::apply_vw, grading.grade_points: today's is made only where its weight
/// is not 0): (v, w), the height v + w (g0 - v) for today's g0 (batter::combine; w 1: g0 alone, also where a
/// coordinate is not finite). prm as batter_apply's.
#[pyfunction(signature = (px, pyy, base, a, b, za, zb, h, rh, ba, bb, m, r, fl, nb, prm, width_delta=None))]
#[allow(clippy::too_many_arguments)]
fn batter_apply_vw<'py>(py: Python<'py>, px: PyReadonlyArray1<'py, f64>, pyy: PyReadonlyArray1<'py, f64>,
                        base: PyReadonlyArray1<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                        b: PyReadonlyArray2<'py, f64>, za: PyReadonlyArray1<'py, f64>, zb: PyReadonlyArray1<'py, f64>,
                        h: PyReadonlyArray1<'py, f64>, rh: PyReadonlyArray1<'py, f64>, ba: PyReadonlyArray1<'py, f64>,
                        bb: PyReadonlyArray1<'py, f64>, m: PyReadonlyArray2<'py, f64>, r: PyReadonlyArray2<'py, f64>,
                        fl: PyReadonlyArray2<'py, u8>, nb: PyReadonlyArray2<'py, i64>,
                        prm: (f64, f64, f64, f64, f64, f64, f64, f64, f64, f64, f64, f64),
                        width_delta: Option<PyReadonlyArray1<'py, f64>>)
                        -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let s = batter::Segs { width_delta: width_delta.as_ref().map(|d| d.as_array()), a: a.as_array(), b: b.as_array(), za: za.as_array(), zb: zb.as_array(), h: h.as_array(),
                           rh: rh.as_array(), ba: ba.as_array(), bb: bb.as_array(), m: m.as_array(),
                           r: r.as_array(), fl: fl.as_array(), nb: nb.as_array() };
    let n = s.h.len();
    if s.width_delta.as_ref().is_some_and(|d| d.len() != n) || s.a.nrows() != n || s.b.nrows() != n || s.a.ncols() < 2 || s.b.ncols() < 2 || s.za.len() != n
        || s.zb.len() != n || s.rh.len() != n || s.ba.len() != n || s.bb.len() != n || s.m.dim() != (n, 4)
        || s.r.dim() != (n, 4) || s.fl.dim() != (n, 2) || s.nb.dim() != (n, 2)
        || s.nb.iter().any(|&v| v < -1 || v >= 2 * n as i64) {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_apply_vw: the segment arrays disagree"));
    }
    let (px, pyy, base) = (px.as_array(), pyy.as_array(), base.as_array());
    if pyy.len() != px.len() || base.len() != px.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_apply_vw: the point arrays disagree"));
    }
    let p = batter::ApplyPrm { l0: prm.0, crest: prm.1, s_lo: prm.2, s_up: prm.3, close_t: prm.4, close_k: prm.5,
                               smooth_k: prm.6, core_blend: prm.7, old_reach: prm.8, old_fade: prm.9, lift: prm.10,
                               bin_m: prm.11 };
    let (v, w) = py.detach(|| batter::apply_vw(px, pyy, base, &s, &p));
    Ok((v.into_pyarray(py), w.into_pyarray(py)))
}

/// batter_apply_vw's heights with today's g0 (batter::combine: v + w (g0 - v), g0 alone at w 1; the same compiled
/// arithmetic as batter_apply's, NaN bits too).
#[pyfunction]
fn batter_combine<'py>(py: Python<'py>, v: PyReadonlyArray1<'py, f64>, w: PyReadonlyArray1<'py, f64>,
                       g0: PyReadonlyArray1<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (v, w, g0) = (v.as_array(), w.as_array(), g0.as_array());
    if w.len() != v.len() || g0.len() != v.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("batter_combine: the arrays disagree"));
    }
    let out: Vec<f64> = (0..v.len()).map(|i| batter::combine(v[i], w[i], g0[i])).collect();
    Ok(out.into_pyarray(py))
}

/// roads.tunnel_sections: a tunnel's road level and its sections from the ground over it, sampled at arc lengths s.
/// The floor: the lower convex hull of (s, g) (the road's level under the covered parts, the ground where it lies
/// open). Each run of samples with cover (g - floor) of at least open_cover is one section: kind 2 (a full tunnel)
/// when its cover reaches full_cover, else 1 (a low arch); the rest 0 (open road). Covered runs of fewer than min_n
/// samples are open, open gaps of fewer than min_n between covered runs covered (the deeper kind). (floor, kinds)
#[pyfunction]
fn tunnel_sections<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                        open_cover: f64, full_cover: f64, min_n: usize)
                        -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>) {
    let (s, g) = (s.as_array(), g.as_array());
    let (s, g) = (s.as_slice().unwrap(), g.as_slice().unwrap());
    let (floor, kinds) = sections_of(s, g, g, open_cover, full_cover, min_n);
    (floor.into_pyarray(py), kinds.into_pyarray(py))
}

/// tunnel_sections with the floor's hull on g (its ends pinned: a joint inside the hill at the tunnel network's
/// height, tunnelchain) and the cover read on cover_g (the real ground there). (floor, kinds)
#[pyfunction]
fn tunnel_sections_cover<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                              cover_g: PyReadonlyArray1<'py, f64>, open_cover: f64, full_cover: f64, min_n: usize)
                              -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>) {
    let (floor, kinds) = sections_of(s.as_slice().unwrap(), g.as_slice().unwrap(), cover_g.as_slice().unwrap(),
                                     open_cover, full_cover, min_n);
    (floor.into_pyarray(py), kinds.into_pyarray(py))
}

fn sections_of(s: &[f64], g: &[f64], gc: &[f64], open_cover: f64, full_cover: f64, min_n: usize)
               -> (Vec<f64>, Vec<i64>) {
    let n = s.len();
    let mut floor = vec![0.0f64; n];
    let kinds;
    if n == 0 {
        return (floor, vec![]);
    }
    // the lower hull (monotone chain over s ascending)
    let mut hull: Vec<usize> = Vec::new();
    for i in 0..n {
        while hull.len() >= 2 {
            let (a, b) = (hull[hull.len() - 2], hull[hull.len() - 1]);
            let cross = (s[b] - s[a]) * (g[i] - g[a]) - (g[b] - g[a]) * (s[i] - s[a]);
            if cross <= 0.0 { hull.pop(); } else { break; }
        }
        hull.push(i);
    }
    let mut k = 0usize;
    for i in 0..n {
        while k + 1 < hull.len() - 1 && s[hull[k + 1]] <= s[i] { k += 1; }
        let (a, b) = (hull[k], hull[(k + 1).min(hull.len() - 1)]);
        floor[i] = if b == a || s[b] <= s[a] { g[a] } else { g[a] + (g[b] - g[a]) * (s[i] - s[a]) / (s[b] - s[a]) };
    }
    kinds = kinds_of(gc, &floor, open_cover, full_cover, min_n);
    (floor, kinds)
}

/// tunnel_sections over a buried floor (tunnelchain::buried_floor): the hull of g, lowered under flat ground the map
/// has a tunnel under (side_l / side_r: the ground beside it) to `need` under it, ramps of `grade` from its ends; the
/// kinds read on cover_g, short open gaps under no cutting closed (tunnelchain::close_gaps). prm: [open_cover,
/// full_cover, need, grade, flat_m, min_run, gap_m, trench_m, open_cover of a buried line, start is a portal, end is a
/// portal (1 / 0), a part of a buried network (1 / 0), the steepest its ramps may be made to be roofed
/// (tunnelchain::Roof; without it a stretch may be dug and roofed nowhere)]; street: per sample whether a street on
/// the ground crosses over it (tunnel_street_marks). (floor, kinds, buried)
#[pyfunction(signature = (s, g, cover_g, side_l, side_r, prm, min_n, street=None))]
#[allow(clippy::too_many_arguments)]
fn tunnel_sections_buried<'py>(py: Python<'py>, s: PyReadonlyArray1<'py, f64>, g: PyReadonlyArray1<'py, f64>,
                               cover_g: PyReadonlyArray1<'py, f64>, side_l: PyReadonlyArray1<'py, f64>,
                               side_r: PyReadonlyArray1<'py, f64>, prm: PyReadonlyArray1<'py, f64>, min_n: usize,
                               street: Option<PyReadonlyArray1<'py, f64>>)
                               -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<i64>>, bool) {
    let (s, g, gc) = (s.as_slice().unwrap(), g.as_slice().unwrap(), cover_g.as_slice().unwrap());
    let prm = prm.as_slice().unwrap();
    let mut ends = if prm.len() >= 11 { (prm[9] > 0.5, prm[10] > 0.5) } else { (true, true) };
    let roof = (prm.len() >= 13).then(|| tunnelchain::Roof {
        covered: prm[8],
        max_grade: prm[12],
        street: street.as_ref().map_or(&[][..], |v| v.as_slice().unwrap()),
    });
    if roof.is_some() && prm[11] <= 0.5 && !g.is_empty() {
        // (a joint of a network the burial left alone, at the ground: the road is in the open there, so a part dug from
        // it needs its ramp as from a portal)
        let last = g.len() - 1;
        ends.0 |= gc[0] - g[0] < prm[0];
        ends.1 |= gc[last] - g[last] < prm[0];
    }
    // (a part of a buried network joined inside: its joints are the network's buried floor, so the hull between them has
    // something over it all along, but not the box under the street: Perth's 1.4 km tunnel under Northbridge lay
    // straight between its joints, 4 m under the streets over it, their road through its roof. Held to its box's cover)
    let bare = match roof {
        Some(r) if prm[11] > 0.5 => r.covered.max(prm[0]),
        _ => prm[0],
    };
    let (floor, buried, short) = tunnelchain::buried_floor_short(s, g, gc, side_l.as_slice().unwrap(),
                                                         side_r.as_slice().unwrap(), bare, prm[2], prm[3], prm[4],
                                                         prm[5], ends, roof);
    // (a part of a buried network, prm[11]: joined inside to a floor the burial lowered, it is the ramp up from it:
    // I-395's 106 m piece from the tunnel under Washington's Mall up to D Street was a tube to its last metre)
    // (a buried line covered only where its box fits under the ground: prm[8], its portals where the ramps reach that;
    // a network's part between joints keeps the hull's own measure: under ground that undulates it was open in places)
    let open = if buried && prm.len() >= 9 { prm[8] } else { prm[0] };
    let buried = buried || (prm.len() >= 12 && prm[11] > 0.5);
    let lids = if short { tunnelchain::keep_lids(s, g, gc, &floor, prm[0], open) } else { gc.to_vec() };
    let mut kinds = kinds_of(&lids, &floor, open, prm[1], min_n);
    if prm.len() >= 8 {
        tunnelchain::close_gaps(s, gc, side_l.as_slice().unwrap(), side_r.as_slice().unwrap(), &mut kinds, prm[6],
                                prm[7]);
    }
    // (and a line that lies mostly shallower than a full tube without having been dug: its portals in the real cutting)
    if roof.is_some() && (buried || tunnelchain::mostly_shallow(s, gc, &floor, &kinds, prm[1])) {
        tunnelchain::boxed_shallow(s, gc, &floor, &mut kinds, prm[1]);
    }
    (floor.into_pyarray(py), kinds.into_pyarray(py), buried)
}

/// The sections' kinds from the ground over the floor: 2 where a covered run (gc - floor >= open_cover, min_n samples
/// or more) reaches full_cover, else 1; open gaps of fewer than min_n samples between covered runs closed.
pub(crate) fn kinds_of(gc: &[f64], floor: &[f64], open_cover: f64, full_cover: f64, min_n: usize) -> Vec<i64> {
    let n = floor.len();
    let mut kinds = vec![0i64; n];
    let covered: Vec<bool> = (0..n).map(|i| gc[i] - floor[i] >= open_cover).collect();
    let mut runs: Vec<(usize, usize, i64)> = Vec::new();
    let mut i = 0usize;
    while i < n {
        if !covered[i] { i += 1; continue; }
        let mut j = i;
        while j + 1 < n && covered[j + 1] { j += 1; }
        let deep = (i..=j).any(|q| gc[q] - floor[q] >= full_cover);
        if j + 1 - i >= min_n { runs.push((i, j, if deep { 2 } else { 1 })); }
        i = j + 1;
    }
    let mut merged: Vec<(usize, usize, i64)> = Vec::new();
    for r in runs {
        if let Some(last) = merged.last_mut() {
            if r.0 - last.1 - 1 < min_n {
                last.1 = r.1;
                last.2 = last.2.max(r.2);
                continue;
            }
        }
        merged.push(r);
    }
    for (a, b, kind) in merged {
        for q in a..=b { kinds[q] = kind; }
    }
    kinds
}

/// grading.resample: points every step m along xy (k, 2), the last point kept, and their arc lengths.
#[pyfunction]
fn resample<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, step: f64)
                 -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>) {
    let p = xy.as_array();
    let k = p.nrows();
    let xs: Vec<f64> = (0..k).map(|i| p[[i, 0]]).collect();
    let ys: Vec<f64> = (0..k).map(|i| p[[i, 1]]).collect();
    let mut s = vec![0.0f64; k];
    for i in 1..k {
        s[i] = s[i - 1] + (xs[i] - xs[i - 1]).dhypot(ys[i] - ys[i - 1]);
    }
    let total = s[k - 1];
    if !(total > 0.0) {
        let a = numpy::ndarray::Array2::from_shape_vec((1, 2), vec![xs[0], ys[0]]).unwrap();
        return (a.into_pyarray(py), vec![0.0f64].into_pyarray(py));
    }
    let count = (total / step).ceil() as usize;          // numpy.arange(0, total, step)
    let mut t: Vec<f64> = (0..count).map(|i| i as f64 * step).collect();
    t.push(total);
    let mut out = Vec::with_capacity(t.len() * 2);
    for &v in &t {
        out.push(np_interp(v, &s, &xs));
        out.push(np_interp(v, &s, &ys));
    }
    let a = numpy::ndarray::Array2::from_shape_vec((t.len(), 2), out).unwrap();
    (a.into_pyarray(py), t.into_pyarray(py))
}

/// The point `dist` m along the polyline (x, y) from its first vertex (its last one when shorter).
fn along(x: &[f64], y: &[f64], dist: f64) -> (f64, f64) {
    let mut left = dist;
    for i in 1..x.len() {
        let l = (x[i] - x[i - 1]).dhypot(y[i] - y[i - 1]);
        if l >= left && l > 0.0 {
            let t = left / l;
            return (x[i - 1] + t * (x[i] - x[i - 1]), y[i - 1] + t * (y[i] - y[i - 1]));
        }
        left -= l;
    }
    (x[x.len() - 1], y[y.len() - 1])
}

/// The candidate lines (points one line after another, offsets (C + 1,)) by the grid cells of their two end points: the
/// lines with an end within join of a point are among near()'s, in ascending order (the brute-force loop's order).
struct EndsGrid {
    cell: f64,
    map: std::collections::HashMap<(i64, i64), Vec<usize>>,
    all: Option<usize>,
}

impl EndsGrid {
    fn new(cxy: &numpy::ndarray::ArrayView2<f64>, coff: &numpy::ndarray::ArrayView1<i64>, join: f64) -> EndsGrid {
        let nc = coff.len().saturating_sub(1);
        // (a non-finite or non-positive join: every line, as before)
        if !(join.is_finite() && join > 0.0) {
            return EndsGrid { cell: 1.0, map: Default::default(), all: Some(nc) };
        }
        let cell = join;
        let mut map: std::collections::HashMap<(i64, i64), Vec<usize>> = Default::default();
        for c in 0..nc {
            let (a, b) = (coff[c] as usize, coff[c + 1] as usize);
            if b < a + 2 { continue; }
            for i in [a, b - 1] {
                let (x, y) = (cxy[[i, 0]], cxy[[i, 1]]);
                if !(x.is_finite() && y.is_finite()) { continue; }      // (never within join of anything)
                let k = ((x / cell).floor() as i64, (y / cell).floor() as i64);
                let v = map.entry(k).or_default();
                if v.last() != Some(&c) { v.push(c); }
            }
        }
        EndsGrid { cell, map, all: None }
    }

    fn near(&self, x: f64, y: f64) -> Vec<usize> {
        if let Some(n) = self.all { return (0..n).collect(); }
        if !(x.is_finite() && y.is_finite()) { return Vec::new(); }
        let (kx, ky) = ((x / self.cell).floor() as i64, (y / self.cell).floor() as i64);
        let mut out = Vec::new();
        for gx in kx - 2..=kx + 2 {            // (+-2: an end exactly join away across a cell edge)
            for gy in ky - 2..=ky + 2 {
                if let Some(v) = self.map.get(&(gx, gy)) { out.extend_from_slice(v); }
            }
        }
        out.sort_unstable();
        out.dedup();
        out
    }
}

/// grading.chain_extensions: for each query (a road part's end: its node, the way the road goes on through it, its
/// smoothing class, its road), the straightest candidate line with an end within join m of the node, of the same class
/// and another road, turning at most turn_deg (directions over look m of each line); its line from the node outward,
/// cut reach m along (each query its own), as points (n, 2) and per-query offsets (q + 1): an empty run for none;
/// and per query the chosen candidate's index (-1 for none). Ties: the lower candidate index (the caller's order).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn chain_extensions<'py>(py: Python<'py>, cand_xy: PyReadonlyArray2<'py, f64>, cand_off: PyReadonlyArray1<'py, i64>,
                         cand_class: PyReadonlyArray1<'py, i64>, cand_road: PyReadonlyArray1<'py, i64>,
                         q_node: PyReadonlyArray2<'py, f64>, q_dir: PyReadonlyArray2<'py, f64>,
                         q_class: PyReadonlyArray1<'py, i64>, q_road: PyReadonlyArray1<'py, i64>,
                         q_reach: PyReadonlyArray1<'py, f64>, join: f64, turn_deg: f64, look: f64)
                         -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>) {
    let (cxy, coff, ccl, crd) = (cand_xy.as_array(), cand_off.as_array(), cand_class.as_array(), cand_road.as_array());
    let (qn, qd, qcl, qrd, qr) = (q_node.as_array(), q_dir.as_array(), q_class.as_array(), q_road.as_array(),
                                  q_reach.as_array());
    let cos_max = turn_deg.to_radians().dcos();
    let grid = EndsGrid::new(&cxy, &coff, join);
    let mut out: Vec<f64> = Vec::new();
    let mut off: Vec<i64> = vec![0];
    let mut which: Vec<i64> = Vec::with_capacity(qn.nrows());
    for q in 0..qn.nrows() {
        let (nx, ny) = (qn[[q, 0]], qn[[q, 1]]);
        let (dx, dy) = (qd[[q, 0]], qd[[q, 1]]);
        let dl = dx.dhypot(dy);
        let mut best: Option<(f64, Vec<f64>, Vec<f64>, usize)> = None;
        if dl > 0.0 {
            for c in grid.near(nx, ny) {
                if ccl[c] != qcl[q] || crd[c] == qrd[q] {
                    continue;
                }
                let (a, b) = (coff[c] as usize, coff[c + 1] as usize);
                if b < a + 2 {
                    continue;
                }
                // (the ends first: most candidates are nowhere near the node)
                let at_start = (cxy[[a, 0]] - nx).dhypot(cxy[[a, 1]] - ny) <= join;
                if !at_start && (cxy[[b - 1, 0]] - nx).dhypot(cxy[[b - 1, 1]] - ny) > join {
                    continue;
                }
                let mut xs: Vec<f64> = (a..b).map(|i| cxy[[i, 0]]).collect();
                let mut ys: Vec<f64> = (a..b).map(|i| cxy[[i, 1]]).collect();
                if !at_start {
                    xs.reverse();
                    ys.reverse();
                }
                let (px, py) = along(&xs, &ys, look);
                let (ex, ey) = (px - xs[0], py - ys[0]);
                let el = ex.dhypot(ey);
                if el <= 0.0 {
                    continue;
                }
                let cos = (dx * ex + dy * ey) / (dl * el);
                if cos >= cos_max && best.as_ref().map_or(true, |b| cos > b.0) {
                    best = Some((cos, xs, ys, c));
                }
            }
        }
        which.push(best.as_ref().map_or(-1, |b| b.3 as i64));
        if let Some((_, xs, ys, _c)) = best {
            // from the node itself, cut reach m along
            out.push(nx);
            out.push(ny);
            let mut left = qr[q];
            for i in 1..xs.len() {
                let l = (xs[i] - xs[i - 1]).dhypot(ys[i] - ys[i - 1]);
                if l >= left {
                    let t = if l > 0.0 { left / l } else { 0.0 };
                    out.push(xs[i - 1] + t * (xs[i] - xs[i - 1]));
                    out.push(ys[i - 1] + t * (ys[i] - ys[i - 1]));
                    break;
                }
                out.push(xs[i]);
                out.push(ys[i]);
                left -= l;
            }
        }
        off.push((out.len() / 2) as i64);
    }
    let a = numpy::ndarray::Array2::from_shape_vec((out.len() / 2, 2), out).unwrap();
    (a.into_pyarray(py), off.into_pyarray(py), which.into_pyarray(py))
}

/// grading node parts: for each query node (n, 2), the candidate lines (cand_xy / cand_off as chain_extensions') with an
/// end within join m of it, as flat indices with per-query offsets (q + 1); each index is the candidate's times 2, plus 1
/// when it is its last point that is at the node.
#[pyfunction]
fn node_parts<'py>(py: Python<'py>, cand_xy: PyReadonlyArray2<'py, f64>, cand_off: PyReadonlyArray1<'py, i64>,
                   q_node: PyReadonlyArray2<'py, f64>, join: f64)
                   -> (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>) {
    let (cxy, coff, qn) = (cand_xy.as_array(), cand_off.as_array(), q_node.as_array());
    let grid = EndsGrid::new(&cxy, &coff, join);
    let mut out: Vec<i64> = Vec::new();
    let mut off: Vec<i64> = vec![0];
    for q in 0..qn.nrows() {
        let (nx, ny) = (qn[[q, 0]], qn[[q, 1]]);
        for c in grid.near(nx, ny) {
            let (a, b) = (coff[c] as usize, coff[c + 1] as usize);
            if b < a + 2 {
                continue;
            }
            if (cxy[[a, 0]] - nx).dhypot(cxy[[a, 1]] - ny) <= join {
                out.push(2 * c as i64);
            } else if (cxy[[b - 1, 0]] - nx).dhypot(cxy[[b - 1, 1]] - ny) <= join {
                out.push(2 * c as i64 + 1);
            }
        }
        off.push(out.len() as i64);
    }
    (out.into_pyarray(py), off.into_pyarray(py))
}

/// routeahead.arc_length_points: the route [lat], [lon] (routing.py's geometry, from the player) sampled every step m
/// along its length (plate carree about its first point), nearest first, up to max_m or the route's end.
#[pyfunction]
fn route_samples<'py>(py: Python<'py>, lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>, max_m: f64,
                      step: f64) -> (Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>) {
    let (lat, lon) = (lat.as_array(), lon.as_array());
    let n = lat.len().min(lon.len());
    let (ola, olo): (Vec<_>, Vec<_>) = routeahead::samples(n, |i| (lat[i], lon[i]), max_m, step)
        .into_iter().unzip();
    (ola.into_pyarray(py), olo.into_pyarray(py))
}

/// grading.median_profile: each sample the median of the samples within half of it (the window shrunk evenly near the
/// ends: an end keeps its own value, a constant grade stays). A bridge deck in the elevation data (a spike a few
/// samples wide) goes; slopes, crests and steps longer than the window stay.
#[pyfunction]
fn median_profile<'py>(py: Python<'py>, z: PyReadonlyArray1<'py, f64>, half: usize) -> Bound<'py, PyArray1<f64>> {
    let z = z.as_array();
    let own;
    let zs = match z.as_slice() { Some(v) => v, None => { own = z.to_vec(); &own } };
    median_core(zs, half).into_pyarray(py)
}

/// median_profile's work on a slice (ruralbank.rs calls it too).
pub(crate) fn median_core(z: &[f64], half: usize) -> Vec<f64> {
    let n = z.len();
    let mut buf: Vec<f64> = Vec::with_capacity(2 * half + 1);
    let out: Vec<f64> = (0..n).map(|i| {
        let h = half.min(i).min(n - 1 - i);
        buf.clear();
        buf.extend((i - h..=i + h).map(|j| z[j]));
        buf.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        buf[h]
    }).collect();
    out
}

/// grading.smooth_profile: Gaussian smoothing of a profile sampled every step m (turned about its end points past the
/// ends, so the ends keep their heights and a constant grade stays).
#[pyfunction]
fn smooth_profile<'py>(py: Python<'py>, z: PyReadonlyArray1<'py, f64>, step: f64, sigma: f64)
                       -> Bound<'py, PyArray1<f64>> {
    let z = z.as_array();
    let own;
    let zs = match z.as_slice() { Some(v) => v, None => { own = z.to_vec(); &own } };
    smooth_core(zs, step, sigma).into_pyarray(py)
}

/// smooth_profile's work on a slice (ruralbank.rs calls it too).
pub(crate) fn smooth_core(z: &[f64], step: f64, sigma: f64) -> Vec<f64> {
    let n = z.len();
    if n < 3 || sigma <= 0.0 {
        return z.to_vec();
    }
    let r = (3.0 * sigma / step).ceil() as usize;
    let mut k: Vec<f64> = (0..=2 * r).map(|i| {
        let x = (i as f64 - r as f64) * step / sigma;
        (-0.5 * (x * x)).dexp()
    }).collect();
    let sum: f64 = k.iter().sum();
    for v in k.iter_mut() {
        *v /= sum;
    }
    // Past the ends: the profile turned about its end point (2 z[0] - z[-i]), so a constant grade carries on to the end
    // and the end keeps its own height. Mirrored (z[-i]), the end was the average of the one side it has: on a 20 %
    // grade 1-2 m off the ground, the next part of the road (the same way split at a junction) off the other way, and
    // the two met in a step at every junction on a slope (GitHub #266). Beyond what one turn reaches (a part shorter than
    // the kernel), the straight line through the part's ends.
    let m = n as isize;
    let grade = (z[n - 1] - z[0]) / (n - 1) as f64;
    let at = |i: isize| -> f64 {
        if i < 0 {
            if -i < m { 2.0 * z[0] - z[(-i) as usize] } else { z[0] + grade * i as f64 }
        } else if i >= m {
            let j = 2 * (m - 1) - i;
            if j >= 0 { 2.0 * z[n - 1] - z[j as usize] } else { z[n - 1] + grade * (i - (m - 1)) as f64 }
        } else {
            z[i as usize]
        }
    };
    let w = 2 * r + 1;
    let out: Vec<f64> = (0..n).map(|j| {
        // numpy.convolve(pad, k, "valid"): out[j] = sum_i pad[j + i] * k[w - 1 - i]
        let mut acc = 0.0;
        for i in 0..w {
            acc += at(j as isize + i as isize - r as isize) * k[w - 1 - i];
        }
        acc
    }).collect();
    out
}

/// roads._seg_dist_min: the distance from (px, py) to the polyline line (k, >= 2).
#[pyfunction]
fn seg_dist_min(line: PyReadonlyArray2<f64>, px: f64, py: f64) -> f64 {
    let l = line.as_array();
    let mut best = f64::INFINITY;
    for i in 0..l.nrows().saturating_sub(1) {
        let (ax, ay) = (l[[i, 0]], l[[i, 1]]);
        let (dx, dy) = (l[[i + 1, 0]] - ax, l[[i + 1, 1]] - ay);
        let l2 = (dx * dx + dy * dy).max(1e-12);
        let t = (((px - ax) * dx + (py - ay) * dy) / l2).clamp(0.0, 1.0);
        let d = (ax + dx * t - px).dhypot(ay + dy * t - py);
        if d < best {
            best = d;
        }
    }
    best
}

/// polygon.contains_points: which points (m, 2) lie inside the ring (n, 2) (even-odd crossings of a ray toward +x:
/// an edge counts when lo <= y < hi and it crosses y right of the point), with its horizontal bands.
#[pyfunction]
fn contains_points<'py>(py: Python<'py>, ring: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>)
                        -> Bound<'py, PyArray1<bool>> {
    let r = ring.as_array();
    let p = pts.as_array();
    let (n, m) = (r.nrows(), p.nrows());
    let mut out = vec![false; m];
    if n < 3 || m == 0 {
        return out.into_pyarray(py);
    }
    let (mut ex0, mut ey0, mut elo, mut ehi, mut esl) = (vec![], vec![], vec![], vec![], vec![]);
    for i in 0..n {
        let (x0, y0) = (r[[i, 0]], r[[i, 1]]);
        let (x1, y1) = (r[[(i + 1) % n, 0]], r[[(i + 1) % n, 1]]);
        if y0 == y1 {
            continue;
        }
        ex0.push(x0);
        ey0.push(y0);
        elo.push(y0.min(y1));
        ehi.push(y0.max(y1));
        esl.push((x1 - x0) / (y1 - y0));
    }
    let ne = ex0.len();
    if ne == 0 {
        return out.into_pyarray(py);
    }
    let (mut bx0, mut bx1, mut by0, mut by1) = (f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY);
    for i in 0..n {
        bx0 = bx0.min(r[[i, 0]]); bx1 = bx1.max(r[[i, 0]]);
        by0 = by0.min(r[[i, 1]]); by1 = by1.max(r[[i, 1]]);
    }
    let nb = 512usize.min(1usize.max(ne / 4));
    let mut h = (by1 - by0) / nb as f64;
    if h == 0.0 {
        h = 1.0;
    }
    let clip = |v: f64| -> usize { (v as i64).clamp(0, nb as i64 - 1) as usize };
    let mut bands: Vec<Vec<usize>> = vec![Vec::new(); nb];
    for e in 0..ne {
        let (b0, b1) = (clip((elo[e] - by0) / h), clip((ehi[e] - by0) / h));
        for b in b0..=b1 {
            bands[b].push(e);
        }
    }
    for j in 0..m {
        let (x, y) = (p[[j, 0]], p[[j, 1]]);
        if !(x >= bx0 && x <= bx1 && y >= by0 && y <= by1) {
            continue;
        }
        let b = (((y - by0) / h) as i64).min(nb as i64 - 1) as usize;
        let mut c = 0u32;
        for &e in &bands[b] {
            if y >= elo[e] && y < ehi[e] && ex0[e] + (y - ey0[e]) * esl[e] > x {
                c += 1;
            }
        }
        out[j] = c & 1 == 1;
    }
    out.into_pyarray(py)
}

fn rf_hash3(i: i64, j: i64, k: i64) -> f64 {
    let mut x = (i as u64).wrapping_mul(0x9E3779B97F4A7C15) ^ (j as u64).wrapping_mul(0xC2B2AE3D27D4EB4F);
    x ^= (k as u64).wrapping_mul(0x165667B19E3779F9);
    x ^= x >> 31;
    x = x.wrapping_mul(0xBF58476D1CE4E5B9);
    x ^= x >> 29;
    (x >> 11) as f64 / (1u64 << 53) as f64
}

fn rf_noise3(x: f64, y: f64, z: f64) -> f64 {
    let (xi, yi, zi) = (x.floor(), y.floor(), z.floor());
    let s = |f: f64| f * f * (3.0 - 2.0 * f);
    let (fx, fy, fz) = (s(x - xi), s(y - yi), s(z - zi));
    let (xi, yi, zi) = (xi as i64, yi as i64, zi as i64);
    let mut out = 0.0;
    for dx in 0..2 {
        let wx = if dx == 1 { fx } else { 1.0 - fx };
        for dy in 0..2 {
            let wy = if dy == 1 { fy } else { 1.0 - fy };
            for dz in 0..2 {
                let wz = if dz == 1 { fz } else { 1.0 - fz };
                out = out + wx * wy * wz * rf_hash3(xi + dx, yi + dy, zi + dz);
            }
        }
    }
    out
}

/// Photo origin and side in ENU, height grid origin and spacing, anchor latitude and longitude.
type RockArea = (f64, f64, f64, f64, f64, f64, f64, f64);

fn rock_core(img: numpy::ndarray::ArrayView3<u8>, u: numpy::ndarray::ArrayView2<f64>,
             (x0, y0, size, ux0, uy0, usp, lat, lon): RockArea) -> Option<numpy::ndarray::Array3<u8>> {
    let steep_a = 38.0_f64.to_radians().dtan();
    let steep_b = 58.0_f64.to_radians().dtan();
    let m_lat = 111320.0;
    let m_lon = m_lat * lat.to_radians().dcos();
    let oct = [(28.0, 0.55), (9.0, 0.3), (3.0, 0.15)];
    let (strata_m, strata_w) = (7.0, 0.10);
    let tint = (1.04f32, 1.0f32, 0.94f32);
    let (desat, darken) = (0.7f64, 0.82f64);
    let px = img.shape()[0];
    let (ny, nx) = (u.nrows(), u.ncols());
    // A bilinear patch's steepest gradient is bounded by its greatest edge differences.
    // The same conservative rejection previously in rockface.rock saves a full texture pass on flat tiles.
    if nx < 2 || ny < 2 { return None; }
    let mut dx = 0.0f64;
    let mut dy = 0.0f64;
    for j in 0..ny {
        for i in 0..nx {
            let z = u[[j, i]];
            if i > 0 { dx = dx.max((z - u[[j, i-1]]).abs()); }
            if j > 0 { dy = dy.max((z - u[[j-1, i]]).abs()); }
        }
    }
    let upper = ((dx.dhypot(dy) / usp - steep_a) / (steep_b - steep_a)).clamp(0.0, 1.0);
    if upper * upper * (3.0 - 2.0 * upper) <= 0.01 { return None; }
    let t = size / px as f64;
    let c: Vec<f64> = (0..px).map(|k| (k as f64 + 0.5) * t).collect();
    let xs: Vec<f64> = c.iter().map(|v| x0 + v).collect();
    let ys: Vec<f64> = c.iter().map(|v| y0 + size - v).collect();
    let fi: Vec<(usize, f64)> = xs.iter().map(|x| {
        let f = ((x - ux0) / usp).clamp(0.0, nx as f64 - 1.000001);
        let i0 = f.floor();
        (i0 as usize, f - i0)
    }).collect();
    let fj: Vec<(usize, f64)> = ys.iter().map(|y| {
        let f = ((y - uy0) / usp).clamp(0.0, ny as f64 - 1.000001);
        let j0 = f.floor();
        (j0 as usize, f - j0)
    }).collect();
    let mut h = vec![0.0f64; px * px];
    for j in 0..px {
        let (j0, wj) = fj[j];
        for i in 0..px {
            let (i0, wi) = fi[i];
            h[j * px + i] = (u[[j0, i0]] * (1.0 - wi) + u[[j0, i0 + 1]] * wi) * (1.0 - wj)
                + (u[[j0 + 1, i0]] * (1.0 - wi) + u[[j0 + 1, i0 + 1]] * wi) * wj;
        }
    }
    // numpy.gradient(H, t): central inside, one-sided at the edges
    let grad = |a: usize, b: usize, n: usize, f: &dyn Fn(usize) -> f64| -> f64 {
        let _ = b;
        if n < 2 {
            0.0
        } else if a == 0 {
            (f(1) - f(0)) / t
        } else if a == n - 1 {
            (f(n - 1) - f(n - 2)) / t
        } else {
            (f(a + 1) - f(a - 1)) / (2.0 * t)
        }
    };
    let mut slope = vec![0.0f64; px * px];
    let mut kk = vec![0.0f64; px * px];
    let mut any = false;
    for j in 0..px {
        for i in 0..px {
            let gx = grad(i, 0, px, &|q| h[j * px + q]);
            let gy = grad(j, 0, px, &|q| h[q * px + i]);
            let sl = gx.dhypot(gy);
            let tt = ((sl - steep_a) / (steep_b - steep_a)).clamp(0.0, 1.0);
            let k = tt * tt * (3.0 - 2.0 * tt);
            slope[j * px + i] = sl;
            kk[j * px + i] = k;
            if k > 0.01 {
                any = true;
            }
        }
    }
    if !any {
        return None;
    }
    let wsum: f64 = oct.iter().map(|o| o.1).sum();
    let mut out = img.to_owned();
    let (one_m_desat, desat32, darken32) = ((1.0 - desat) as f32, desat as f32, darken as f32);
    let lw = (0.299f32, 0.587f32, 0.114f32);
    for j in 0..px {
        for i in 0..px {
            let q = j * px + i;
            let k = kk[q];
            if !(k > 0.01) {
                continue;
            }
            let (hs, sl) = (h[q], slope[q]);
            let ex = lon * m_lon + xs[i];
            let nyv = lat * m_lat + ys[j];
            let foot = t * sl.max(1.0);
            let mut n = 0.0f64;
            for &(scale, w) in &oct {
                let a = (1.0 - 1.5 * foot / scale).clamp(0.0, 1.0) * w;
                if a > 0.0 {
                    n += a * (rf_noise3(ex / scale, nyv / scale, hs / scale) - 0.5);
                }
            }
            n /= wsum;
            let sa = (1.0 - 1.5 * foot / strata_m).clamp(0.0, 1.0);
            let strata = sa * (2.0 * std::f64::consts::PI * hs / strata_m + 3.0 * n).dsin() * strata_w;
            let f = [img[[j, i, 0]] as f32 / 255.0, img[[j, i, 1]] as f32 / 255.0, img[[j, i, 2]] as f32 / 255.0];
            let lum = f[0] * lw.0 + f[1] * lw.1 + f[2] * lw.2;
            let tints = [tint.0, tint.1, tint.2];
            let mult = 1.0 + 0.55 * n + strata;
            for ch in 0..3 {
                let rockc = (f[ch] * one_m_desat + lum * desat32) * tints[ch] * darken32;
                let rc = rockc as f64 * mult;
                let mixed = f[ch] as f64 * (1.0 - k) + rc * k;
                out[[j, i, ch]] = (mixed * 255.0).round_ties_even().clamp(0.0, 255.0) as u8;
            }
        }
    }
    Some(out)
}

fn rock<'py>(py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, u: PyReadonlyArray2<'py, f64>, area: RockArea)
             -> PyResult<Option<Bound<'py, numpy::PyArray3<u8>>>> {
    let (img, u) = (rgb.as_array(), u.as_array());
    if img.shape()[0] != img.shape()[1] || img.shape()[2] != 3 {
        return Err(pyo3::exceptions::PyValueError::new_err("rock: expected a square RGB photo"));
    }
    Ok(py.detach(|| rock_core(img, u, area)).map(|o| o.into_pyarray(py)))
}

/// The byte of imagery._to_srgb for a float32 in [0, 1]: rint(x ** (1 / 2.2) * 255).
fn srgb_byte(x: f32) -> u8 {
    let inv = (1.0f64 / 2.2) as f32;
    (x.dpowf(inv) * 255.0f32).round_ties_even().clamp(0.0, 255.0) as u8
}

/// For k = 1..255 the smallest float32 in [0, 1] whose srgb_byte is >= k (the byte of x is then the number of
/// thresholds <= x; srgb_byte never decreases in x, checked over every float32 in [0, 1] by srgb_monotonic).
fn srgb_thresholds() -> &'static [f32; 255] {
    static T: std::sync::OnceLock<[f32; 255]> = std::sync::OnceLock::new();
    T.get_or_init(|| {
        let mut t = [0f32; 255];
        for k in 1..=255u32 {
            let (mut lo, mut hi) = (0u32, 1.0f32.to_bits());     // positive floats order as their bits
            while lo < hi {
                let mid = lo + (hi - lo) / 2;
                if (srgb_byte(f32::from_bits(mid)) as u32) >= k { hi = mid } else { lo = mid + 1 }
            }
            t[(k - 1) as usize] = f32::from_bits(lo);
        }
        t
    })
}

/// Whether srgb_byte never decreases over every float32 in [0, 1] (the thresholds' premise; a test calls it).
#[pyfunction]
fn srgb_monotonic() -> bool {
    let mut prev = 0u8;
    for b in 0..=1.0f32.to_bits() {
        let v = srgb_byte(f32::from_bits(b));
        if v < prev {
            return false;
        }
        prev = v;
    }
    true
}

/// mip_levels' levels (fartex.rs dds_levels calls it too); img (h, w, 3 or 4).
/// Rows of out (row_len values each) filled by f(row, its values) on up to 8 threads in bands (each value from its own
/// inputs only: the same numbers as one thread).
fn par_rows<T: Send, F: Fn(usize, &mut [T]) + Sync>(out: &mut [T], row_len: usize, f: F) {
    // (the process's shared cap, par.rs: a thread per 64 k values at most)
    par::rows(out, row_len, par::threads_for(out.len(), 1 << 16), f)
}

pub(crate) fn mip_levels_core(img: numpy::ndarray::ArrayView3<u8>, lut: numpy::ndarray::ArrayView1<f32>, sharpen: f32)
                              -> Vec<numpy::ndarray::Array3<u8>> {
    let nc = img.shape()[2];
    let (mut h, mut w) = (img.shape()[0], img.shape()[1]);
    let to_lin = |i: usize, v: u8| -> f32 { if i % nc < 3 { lut[v as usize] } else { v as f32 / 255.0f32 } };
    let owned;
    let src: &[u8] = match img.as_slice() {
        Some(sl) => sl,
        None => { owned = img.iter().copied().collect::<Vec<u8>>(); &owned }
    };
    let mut out = Vec::new();
    let mut lin: Vec<f32>;
    if h > 1 && w > 1 {
        // level 1 from the bytes at once (the level-0 floats were 268 MB for a 4096² RGBA photo): the vertical then the
        // horizontal averages, in that order, of the same floats
        let (nh, nw) = (h / 2, w / 2);
        let row0 = w * nc;
        lin = vec![0f32; nh * nw * nc];
        par_rows(&mut lin, nw * nc, |y, r| {
            for x in 0..nw {
                for c in 0..nc {
                    let a = (2 * y) * row0 + (2 * x) * nc + c;
                    let b = a + row0;
                    let v0 = 0.5f32 * (to_lin(a, src[a]) + to_lin(b, src[b]));
                    let v1 = 0.5f32 * (to_lin(a + nc, src[a + nc]) + to_lin(b + nc, src[b + nc]));
                    r[x * nc + c] = 0.5f32 * (v0 + v1);
                }
            }
        });
        h = nh;
        w = nw;
        out.push(mip_finish(&lin, h, w, nc, sharpen));
    } else {
        lin = src.iter().enumerate().map(|(i, &v)| to_lin(i, v)).collect();
    }
    while h.max(w) > 1 {
        let (mut nh, mut nw) = (h, w);
        if h > 1 {
            nh = h / 2;
            let mut nl = vec![0f32; nh * w * nc];
            let rl = w * nc;
            par_rows(&mut nl, rl, |y, r| {
                for x in 0..rl {
                    r[x] = 0.5f32 * (lin[(2 * y) * rl + x] + lin[(2 * y + 1) * rl + x]);
                }
            });
            lin = nl;
        }
        if w > 1 {
            nw = w / 2;
            let mut nl = vec![0f32; nh * nw * nc];
            par_rows(&mut nl, nw * nc, |y, r| {
                for x in 0..nw {
                    for c in 0..nc {
                        r[x * nc + c] = 0.5f32 * (lin[(y * w + 2 * x) * nc + c] + lin[(y * w + 2 * x + 1) * nc + c]);
                    }
                }
            });
            lin = nl;
        }
        h = nh;
        w = nw;
        out.push(mip_finish(&lin, h, w, nc, sharpen));
    }
    out
}

/// A mip level's bytes from its (unsharpened) linear floats: sharpened (3 x 3 box, edge-padded) where both sides are
/// >= 4, back to sRGB; the alpha as averaged.
fn mip_finish(lin: &[f32], h: usize, w: usize, nc: usize, sharpen: f32) -> numpy::ndarray::Array3<u8> {
    let lev: Vec<f32> = if h.min(w) >= 4 && sharpen > 0.0 {
        let at = |y: isize, x: isize, c: usize| -> f32 {
            let yy = y.clamp(0, h as isize - 1) as usize;
            let xx = x.clamp(0, w as isize - 1) as usize;
            lin[(yy * w + xx) * nc + c]
        };
        let mut l2 = lin.to_vec();           // (alpha kept as averaged)
        let row = w * nc;
        // the interior: no clamping (the same sum, term by term)
        par_rows(&mut l2, row, |y, r| {
            if y == 0 || y == h - 1 {
                return;
            }
            for x in 1..w - 1 {
                for c in 0..3 {
                    let q = y * row + x * nc + c;
                    let blur = (lin[q - row - nc] + lin[q - row] + lin[q - row + nc] + lin[q - nc] + lin[q]
                        + lin[q + nc] + lin[q + row - nc] + lin[q + row] + lin[q + row + nc]) / 9.0f32;
                    r[x * nc + c] = lin[q] + sharpen * (lin[q] - blur);
                }
            }
        });
        for y in 0..h as isize {
            for x in 0..w as isize {
                if y > 0 && y < h as isize - 1 && x > 0 && x < w as isize - 1 {
                    continue;
                }
                for c in 0..3 {
                    // the numpy sum's order: rows top to bottom, each left to right
                    let blur = (at(y - 1, x - 1, c) + at(y - 1, x, c) + at(y - 1, x + 1, c) + at(y, x - 1, c)
                        + at(y, x, c) + at(y, x + 1, c) + at(y + 1, x - 1, c) + at(y + 1, x, c)
                        + at(y + 1, x + 1, c)) / 9.0f32;
                    let v = at(y, x, c);
                    l2[((y as usize) * w + x as usize) * nc + c] = v + sharpen * (v - blur);
                }
            }
        }
        l2
    } else {
        lin.to_vec()
    };
    let th = srgb_thresholds();
    let mut bytes = vec![0u8; lev.len()];
    par_rows(&mut bytes, w * nc, |y, r| {
        for (k, b) in r.iter_mut().enumerate() {
            let i = y * w * nc + k;
            let c = lev[i].clamp(0.0, 1.0);
            *b = if i % nc < 3 {
                th.partition_point(|&t| t <= c) as u8      // the byte the formula gives (monotonic: thresholds)
            } else {
                (c * 255.0f32 + 0.5f32) as u8
            };
        }
    });
    numpy::ndarray::Array3::from_shape_vec((h, w, nc), bytes).unwrap()
}

/// imagery.mip_arrays below level 0: the levels 1.. (uint8 [h, w, c], c 3 or 4) of a power-of-two image: linear-light
/// (lut: the 256 float32 values of _TO_LIN) 2 x 2 averages, each from the previous unsharpened one, then sharpened
/// by sharpen (3 x 3 box, edge-padded) where both sides are >= 4, back to sRGB (x ** (1 / 2.2)), as the numpy code
/// in float32. A 4th channel (alpha: the terrain cache's ambient occlusion) is averaged as it is, not sharpened (the
/// 3-channel loop read an RGBA image's bytes as RGB: grey mips under the photo's, GitHub #115, 2026-10-23).
#[pyfunction]
fn mip_levels<'py>(py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, lut: PyReadonlyArray1<'py, f32>, sharpen: f32)
                   -> PyResult<Vec<Bound<'py, numpy::PyArray3<u8>>>> {
    let img = rgb.as_array();
    let lut = lut.as_array();
    let nc = img.shape()[2];
    if nc != 3 && nc != 4 {
        return Err(pyo3::exceptions::PyValueError::new_err(format!("mip_levels: 3 or 4 channels, not {}", nc)));
    }
    let levels = py.detach(|| mip_levels_core(img, lut, sharpen));
    Ok(levels.into_iter().map(|a| a.into_pyarray(py)).collect())
}

fn polyline_min_dist(l: &numpy::ndarray::ArrayView2<f64>, px: f64, py: f64) -> f64 {
    let mut best = f64::INFINITY;
    for i in 0..l.nrows().saturating_sub(1) {
        let (ax, ay) = (l[[i, 0]], l[[i, 1]]);
        let (dx, dy) = (l[[i + 1, 0]] - ax, l[[i + 1, 1]] - ay);
        let l2 = (dx * dx + dy * dy).max(1e-12);
        let t = (((px - ax) * dx + (py - ay) * dy) / l2).clamp(0.0, 1.0);
        let d = (ax + dx * t - px).dhypot(ay + dy * t - py);
        if d < best {
            best = d;
        }
    }
    best
}

/// islands._crosses: whether road pts (k, >= 2) runs through the inside of the loop poly (n, 2): its samples every
/// ~2 m inside the loop (even-odd) and farther than margin from the loop's closed line.
#[pyfunction]
fn loop_crossed(poly: PyReadonlyArray2<f64>, pts: PyReadonlyArray2<f64>, margin: f64) -> bool {
    loop_crossed_by(&poly.as_array(), &pts.as_array(), margin)
}

/// Whether one of the roads (road k: xy[off[k]..off[k + 1]], its box boxes[k] x0, y0, x1, y1) but those of skip runs
/// through the inside of the loop poly: loop_crossed of each whose box meets the loop's. (islands.find asked road by
/// road: the hundreds of thousands of loops of a bundle of one-way streets.)
#[pyfunction]
fn loop_crossed_any(poly: PyReadonlyArray2<f64>, boxes: PyReadonlyArray2<f64>, off: PyReadonlyArray1<i64>,
                    xy: PyReadonlyArray2<f64>, skip: Vec<usize>, margin: f64) -> PyResult<bool> {
    let (pl, b, off, xy) = (poly.as_array(), boxes.as_array(), off.as_slice()?, xy.as_array());
    if b.ncols() != 4 || off.len() != b.nrows() + 1 || off.windows(2).any(|w| w[0] < 0 || w[0] > w[1])
        || off[off.len() - 1] as usize > xy.nrows() {
        return Err(pyo3::exceptions::PyValueError::new_err("loop_crossed_any: inconsistent roads"));
    }
    let (mut lx, mut ly, mut hx, mut hy) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for r in pl.rows() {
        lx = lx.min(r[0]); hx = hx.max(r[0]);
        ly = ly.min(r[1]); hy = hy.max(r[1]);
    }
    Ok((0..b.nrows()).any(|k| b[[k, 0]] <= hx && b[[k, 1]] <= hy && b[[k, 2]] >= lx && b[[k, 3]] >= ly
        && !skip.contains(&k)
        && loop_crossed_by(&pl, &xy.slice(numpy::ndarray::s![off[k] as usize..off[k + 1] as usize, ..]), margin)))
}

fn loop_crossed_by(pl: &numpy::ndarray::ArrayView2<f64>, p: &numpy::ndarray::ArrayView2<f64>, margin: f64) -> bool {
    let n = pl.nrows();
    if n == 0 || p.nrows() == 0 {
        return false;
    }
    let (mut lx, mut ly, mut hx, mut hy) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for i in 0..n {
        lx = lx.min(pl[[i, 0]]); hx = hx.max(pl[[i, 0]]);
        ly = ly.min(pl[[i, 1]]); hy = hy.max(pl[[i, 1]]);
    }
    let (lx, ly, hx, hy) = (lx - 1.0, ly - 1.0, hx + 1.0, hy + 1.0);
    let (mut mx, mut my, mut nx, mut ny) = (f64::NEG_INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::INFINITY);
    for i in 0..p.nrows() {
        mx = mx.max(p[[i, 0]]); nx = nx.min(p[[i, 0]]);
        my = my.max(p[[i, 1]]); ny = ny.min(p[[i, 1]]);
    }
    if mx < lx || my < ly || nx > hx || ny > hy {
        return false;
    }
    let px: Vec<f64> = (0..n).map(|i| pl[[i, 0]]).collect();
    let pys: Vec<f64> = (0..n).map(|i| pl[[i, 1]]).collect();
    let mut ring = numpy::ndarray::Array2::<f64>::zeros((n + 1, 2));
    for i in 0..=n {
        ring[[i, 0]] = pl[[i % n, 0]];
        ring[[i, 1]] = pl[[i % n, 1]];
    }
    let rv = ring.view();
    for i in 0..p.nrows() - 1 {
        let (ax, ay, bx, by) = (p[[i, 0]], p[[i, 1]], p[[i + 1, 0]], p[[i + 1, 1]]);
        let k = 1usize.max(((bx - ax).dhypot(by - ay) / 2.0) as usize);
        for s in 0..k {
            let t = (s as f64 + 0.5) / k as f64;
            let (qx, qy) = (ax + (bx - ax) * t, ay + (by - ay) * t);
            if inside(&px, &pys, qx, qy) && polyline_min_dist(&rv, qx, qy) > margin {
                return true;
            }
        }
    }
    false
}

/// junctions._on_carriageway's test: whether any point (m, 2) lies closer than h to the polyline (k, >= 2).
#[pyfunction]
fn any_within(pts: PyReadonlyArray2<f64>, line: PyReadonlyArray2<f64>, h: f64) -> bool {
    let p = pts.as_array();
    let l = line.as_array();
    (0..p.nrows()).any(|i| polyline_min_dist(&l, p[[i, 0]], p[[i, 1]]) < h)
}

/// buildings._shared_walls: per ring, the number of other rings with at least two vertices within tol of one of its
/// edges. Rings concatenated in coords (N, 2) with offsets offs (n + 1); cents / rads / order as the Python computes
/// them (numpy's means, so the same prefilter); the same arithmetic in the same order as the numpy expressions.
#[pyfunction]
fn shared_walls(coords: PyReadonlyArray2<f64>, offs: PyReadonlyArray1<i64>, cents: PyReadonlyArray2<f64>,
                rads: PyReadonlyArray1<f64>, order: PyReadonlyArray1<i64>, tol: f64) -> Vec<i64> {
    let c = coords.as_array();
    let o = offs.as_array();
    let ce = cents.as_array();
    let r = rads.as_array();
    let ord = order.as_array();
    let n = r.len();
    let mut cnt = vec![0i64; n];
    if n < 2 {
        return cnt;
    }
    let xs: Vec<f64> = ord.iter().map(|&i| ce[[i as usize, 0]]).collect();
    // np.searchsorted(side="left"): the first index whose value is >= v
    let left = |v: f64| -> usize { xs.partition_point(|&x| x < v) };
    for &iu in ord.iter() {
        let i = iu as usize;
        let lo = left(ce[[i, 0]] - r[i] - 30.0);
        let hi = left(ce[[i, 0]] + r[i] + 30.0);
        let (ia, ib) = (o[i] as usize, o[i + 1] as usize);
        let ni = ib - ia;
        for k in lo..hi.max(lo) {
            let j = ord[k] as usize;
            if j == i || (ce[[j, 0]] - ce[[i, 0]]).dhypot(ce[[j, 1]] - ce[[i, 1]]) > r[i] + r[j] + tol {
                continue;
            }
            let (ja, jb) = (o[j] as usize, o[j + 1] as usize);
            let mut close = 0usize;
            'pts: for pj in ja..jb {
                let (px, py) = (c[[pj, 0]], c[[pj, 1]]);
                for e in 0..ni {
                    let (ax, ay) = (c[[ia + e, 0]], c[[ia + e, 1]]);
                    let bi = ia + (e + 1) % ni;
                    let (dx, dy) = (c[[bi, 0]] - ax, c[[bi, 1]] - ay);
                    let l2 = (dx * dx + dy * dy).max(1e-9);
                    let t = (((px - ax) * dx + (py - ay) * dy) / l2).clamp(0.0, 1.0);
                    let (qx, qy) = (ax + t * dx, ay + t * dy);
                    if (px - qx).dhypot(py - qy) < tol {
                        close += 1;
                        if close >= 2 {
                            break 'pts;
                        }
                    }
                }
            }
            if close >= 2 {
                cnt[i] += 1;
            }
        }
    }
    cnt
}

/// numpy's float remainder (np.remainder / %) for a positive divisor: fmod, moved into [0, b), -0 as +0.
fn np_mod_f32(a: f32, b: f32) -> f32 {
    let m = a % b;
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) { m + b } else { m }
    } else {
        0.0f32.copysign(b)
    }
}

/// season._smooth for float32 x with Python-float edges: t = clip((x - a) / (b - a), 0, 1), t * t * (3 - 2 t).
pub(crate) fn sm_f32(x: f32, a: f64, b: f64) -> f32 {
    let t = ((x - a as f32) / ((b - a) as f32)).max(0.0).min(1.0);
    t * t * (3.0f32 - 2.0f32 * t)
}

/// season.grade's per-texel part (fartex.rs season_img): the vegetation texels (green the largest channel; hue
/// 60-175 deg ramps, saturation 0.12-0.22) of img (h, w, 3) moved toward fall / winter / spring with the noise n,
/// pick and canopy (h, w), the float32 operations of the numpy code it replaced, in its order. None: no vegetation
/// texel (unchanged).
#[allow(clippy::too_many_arguments)]
pub(crate) fn season_grade_core(img: numpy::ndarray::ArrayView3<u8>, nv_: numpy::ndarray::ArrayView2<f32>,
                                pk: numpy::ndarray::ArrayView2<f32>, cn: numpy::ndarray::ArrayView2<f32>, fall: f64,
                                winter: f64, spring: f64, pl: numpy::ndarray::ArrayView2<f32>, fall_yellow: f64,
                                winter_desat: f64) -> Option<numpy::ndarray::Array3<u8>> {
    let (hh, ww) = (img.shape()[0], img.shape()[1]);
    let mut out = img.to_owned();
    let mut any = false;
    let w_fall = (1.0f64).min(fall * 1.6) as f32;
    let (ta, tb) = (0.62 - 0.5 * fall, 0.72 - 0.5 * fall);
    let (fy, fl, wi, sp) = (fall_yellow as f32, fall as f32, winter as f32, spring as f32);
    let wd = winter_desat as f32;
    let k255 = 255.0f32;
    for y in 0..hh {
        for x in 0..ww {
            let (r8, g8, b8) = (img[[y, x, 0]], img[[y, x, 1]], img[[y, x, 2]]);
            if !(g8 >= r8 && g8 >= b8) {
                continue;
            }
            // season._hsv
            let (r, g, b) = (r8 as f32 / k255, g8 as f32 / k255, b8 as f32 / k255);
            let mx = r.max(g).max(b);
            let mn = r.min(g).min(b);
            let d = mx - mn + 1e-6f64 as f32;
            let hraw = if mx == r {
                np_mod_f32((g - b) / d, 6.0)
            } else if mx == g {
                (b - r) / d + 2.0
            } else {
                (r - g) / d + 4.0
            } * 60.0f32;
            let hv = np_mod_f32(hraw, 360.0);
            let sv = if mx > 0.0 { (mx - mn) / (mx + 1e-6f64 as f32) } else { 0.0 };
            let vg = sm_f32(hv, 60.0, 75.0) * (1.0f32 - sm_f32(hv, 160.0, 175.0)) * sm_f32(sv, 0.12, 0.22);
            if !(vg > 0.01f64 as f32) {
                continue;
            }
            any = true;
            let vv = mx;
            let (nn, pkk, cg) = (nv_[[y, x]], pk[[y, x]], cn[[y, x]]);
            let turned = sm_f32(nn, ta, tb);
            let k = (pkk * 3.0f32).max(0.0).min(2.999f64 as f32) as i8 as usize;
            let (th, tv, ts) = (pl[[k, 0]], pl[[k, 1]], pl[[k, 2]]);
            let w = vg * cg * turned * w_fall;
            let mut nh = hv + (55.0f32 - hv) * vg * fy * fl;
            nh = nh + (th - nh) * w;
            let mut ns = sv * (1.0f32 + (ts - 1.0f32) * w);
            let mut nvv = vv * (1.0f32 + (tv - 1.0f32) * w);
            if winter > 0.0 {
                let bare = vg * cg * wi * sm_f32(nn, 0.25, 0.4);
                nh = nh + (30.0f32 - nh) * bare;
                ns = ns * (1.0f32 - wd * bare);
                nvv = nvv * (1.0f32 + 0.15f64 as f32 * bare);
            }
            if spring > 0.0 {
                let f = vg * sp;
                nh = nh + (82.0f32 - nh) * 0.5f32 * f;
                nvv = nvv * (1.0f32 + 0.08f64 as f32 * f);
                ns = ns * (1.0f32 + 0.1f64 as f32 * f);
            }
            // season._rgb
            let s_ = ns.max(0.0).min(1.0);
            let v_ = nvv.max(0.0).min(1.0);
            let h6 = np_mod_f32(nh, 360.0) / 60.0f32;
            let fl6 = h6.floor();
            let i = ((fl6 as i8) as i32).rem_euclid(6) as usize;
            let f = h6 - fl6;
            let p = v_ * (1.0f32 - s_);
            let q = v_ * (1.0f32 - f * s_);
            let t = v_ * (1.0f32 - (1.0f32 - f) * s_);
            let four = [v_, q, p, t];
            const RI: [usize; 6] = [0, 1, 2, 2, 3, 0];
            const GI: [usize; 6] = [3, 0, 0, 1, 2, 2];
            const BI: [usize; 6] = [2, 2, 3, 0, 0, 1];
            let px = [four[RI[i]], four[GI[i]], four[BI[i]]];
            for c in 0..3 {
                out[[y, x, c]] = crate::fartex::rint_small(px[c] * 255.0f32).max(0.0).min(255.0) as u8;
            }
        }
    }
    if any { Some(out) } else { None }
}

/// cdae.tangents: per-vertex tangents (xyz, w) by Lengyel's method, the numpy code's operations in its order (the
/// corner sums in bincount's order: corner 0 of every triangle, then 1, then 2; 3-term dots left to right).
#[pyfunction]
fn tangents<'py>(py: Python<'py>, v: PyReadonlyArray2<'py, f64>, uv: PyReadonlyArray2<'py, f64>,
                 nrm: PyReadonlyArray2<'py, f64>, idx: PyReadonlyArray2<'py, i64>) -> Bound<'py, PyArray2<f64>> {
    let (v, uv, nr, ix) = (v.as_array(), uv.as_array(), nrm.as_array(), idx.as_array());
    let out = release(py, ix.shape()[0] * 20, || cdaeshade::core::tangents(
        v.nrows(), ix.nrows(), |i| [v[[i, 0]], v[[i, 1]], v[[i, 2]]], |i| [uv[[i, 0]], uv[[i, 1]]],
        |i| [nr[[i, 0]], nr[[i, 1]], nr[[i, 2]]],
        |i| [ix[[i, 0]] as usize, ix[[i, 1]] as usize, ix[[i, 2]] as usize], |x| x));
    let out = numpy::ndarray::Array2::from_shape_vec((v.nrows(), 4), out).unwrap();
    out.into_pyarray(py)
}

/// season._noise at one point: smooth value noise in [0, 1] (float32) on the unit lattice; numpy's int64 hash with
/// its wrap-around products and arithmetic shifts, the float32 smoothstep and lerps in its order (fartex.rs).
pub(crate) fn season_noise_at(xv: f32, yv: f32, seed: i64) -> f32 {
    let sd = seed.wrapping_mul(83492791);
    let h = |ix: f32, iy: f32| -> f32 {
        let mut v = (ix as i64).wrapping_mul(73856093) ^ (iy as i64).wrapping_mul(19349663) ^ sd;
        v = (v ^ (v >> 13)).wrapping_mul(1274126177);
        ((v ^ (v >> 16)) & 0xFFFF) as f32 / 65535.0f32
    };
    let (x0, y0) = (xv.floor(), yv.floor());
    let (mut fx, mut fy) = (xv - x0, yv - y0);
    fx = fx * fx * (3.0f32 - 2.0f32 * fx);
    fy = fy * fy * (3.0f32 - 2.0f32 * fy);
    let (a, b, c, d) = (h(x0, y0), h(x0 + 1.0, y0), h(x0, y0 + 1.0), h(x0 + 1.0, y0 + 1.0));
    (a + (b - a) * fx) + ((c + (d - c) * fx) - (a + (b - a) * fx)) * fy
}

/// A TIFF tile of float32 samples stored with the floating-point predictor (3; the Copernicus DEM): each row holds
/// its w values' bytes as 4 planes, most significant first, differenced byte by byte along the row (cog.py). Returns
/// the (h, w) values in native order.
#[pyfunction]
fn float_predictor_f32<'py>(py: Python<'py>, data: &[u8], w: usize, h: usize) -> PyResult<Bound<'py, PyArray2<f32>>> {
    let row = w * 4;
    if data.len() < row * h {
        return Err(pyo3::exceptions::PyValueError::new_err("float_predictor_f32: tile data too short"));
    }
    let out = py.detach(|| {
        let mut v = vec![0f32; w * h];
        let mut b = vec![0u8; row];
        for r in 0..h {
            let src = &data[r * row..(r + 1) * row];
            let mut acc = 0u8;
            for (k, &x) in src.iter().enumerate() {
                acc = acc.wrapping_add(x);
                b[k] = acc;
            }
            for c in 0..w {
                v[r * w + c] = f32::from_be_bytes([b[c], b[w + c], b[2 * w + c], b[3 * w + c]]);
            }
        }
        v
    });
    Ok(numpy::ndarray::Array2::from_shape_vec((h, w), out).unwrap().into_pyarray(py))
}

/// Bilinear samples of a grid (h, w float32, h and w >= 2) at fractional pixel coordinates (fx, fy: column, row of
/// pixel centres): the cell's corners clamped into the grid (ix in [0, w - 2]) and the weights into [0, 1], as
/// dem.sample did in numpy (float64 arithmetic in its order). The DEM's Web-Mercator mosaics and the polar DEM's
/// latitude / longitude grids (polardem.py).
#[pyfunction]
fn bilinear_grid<'py>(
    py: Python<'py>,
    grid: PyReadonlyArray2<'py, f32>,
    fx: PyReadonlyArray1<'py, f64>,
    fy: PyReadonlyArray1<'py, f64>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let g = grid.as_array();
    let (h, w) = (g.shape()[0], g.shape()[1]);
    if h < 2 || w < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_grid: the grid needs 2 x 2 pixels"));
    }
    let (xs, ys) = (fx.as_array(), fy.as_array());
    if xs.len() != ys.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_grid: fx and fy differ in length"));
    }
    let out = py.detach(|| {
        numpy::ndarray::Array1::from_shape_fn(xs.len(), |i| {
            let (x, y) = (xs[i], ys[i]);
            let ix = (x.floor() as i64).clamp(0, w as i64 - 2) as usize;
            let iy = (y.floor() as i64).clamp(0, h as i64 - 2) as usize;
            let wx = (x - ix as f64).clamp(0.0, 1.0);
            let wy = (y - iy as f64).clamp(0.0, 1.0);
            let (v00, v10) = (g[[iy, ix]] as f64, g[[iy, ix + 1]] as f64);
            let (v01, v11) = (g[[iy + 1, ix]] as f64, g[[iy + 1, ix + 1]] as f64);
            (v00 * (1.0 - wx) + v10 * wx) * (1.0 - wy) + (v01 * (1.0 - wx) + v11 * wx) * wy
        })
    });
    Ok(out.into_pyarray(py))
}

mod norm;
pub use norm::py_hypot;

#[pyfunction]
fn py_hypot_test<'py>(py: Python<'py>, x: PyReadonlyArray1<'py, f64>, y: PyReadonlyArray1<'py, f64>) -> Bound<'py, PyArray1<f64>> {
    let (x, y) = (x.as_array(), y.as_array());
    numpy::ndarray::Array1::from_shape_fn(x.len(), |i| py_hypot(x[i], y[i])).into_pyarray(py)
}

/// Python's repr() of a finite float (the shortest digits that read back the same; fixed notation for a decimal
/// exponent from -4 to 15, else d.ddde-XX), for hashes made of repr()s (buildings._hash01).
pub fn py_float_repr(x: f64) -> String {
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    let s = format!("{:e}", x);                 // shortest round-trip digits: "-1.2345e-7"
    let (mant, exp) = s.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let (neg, mant) = if let Some(m) = mant.strip_prefix('-') { (true, m) } else { (false, mant) };
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let decpt = exp + 1;                        // digits d1 d2 ... = 0.d1d2... x 10^decpt
    let mut out = String::new();
    if neg { out.push('-'); }
    if decpt > -4 && decpt <= 16 {
        if decpt <= 0 {
            out.push_str("0.");
            for _ in 0..(-decpt) { out.push('0'); }
            out.push_str(&digits);
        } else if (decpt as usize) >= digits.len() {
            out.push_str(&digits);
            for _ in 0..(decpt as usize - digits.len()) { out.push('0'); }
            out.push_str(".0");
        } else {
            out.push_str(&digits[..decpt as usize]);
            out.push('.');
            out.push_str(&digits[decpt as usize..]);
        }
    } else {
        out.push_str(&digits[..1]);
        if digits.len() > 1 {
            out.push('.');
            out.push_str(&digits[1..]);
        }
        let e = decpt - 1;
        out.push('e');
        out.push(if e < 0 { '-' } else { '+' });
        out.push_str(&format!("{:02}", e.abs()));
    }
    out
}

/// BLAKE2b (RFC 7693) of data with an 8-byte digest, unkeyed: hashlib.blake2b(data, digest_size=8).digest() as a
/// little-endian u64.
pub fn blake2b_8(data: &[u8]) -> u64 {
    const IV: [u64; 8] = [0x6a09e667f3bcc908, 0xbb67ae8584caa73b, 0x3c6ef372fe94f82b, 0xa54ff53a5f1d36f1,
                          0x510e527fade682d1, 0x9b05688c2b3e6c1f, 0x1f83d9abfb41bd6b, 0x5be0cd19137e2179];
    const SIGMA: [[usize; 16]; 12] = [
        [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
        [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4], [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
        [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13], [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
        [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11], [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
        [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5], [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
        [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3]];
    let mut h = IV;
    h[0] ^= 0x0101_0000 ^ 8;                    // digest length 8, no key, fanout 1, depth 1
    let compress = |h: &mut [u64; 8], block: &[u8; 128], t: u128, last: bool| {
        let mut m = [0u64; 16];
        for i in 0..16 {
            m[i] = u64::from_le_bytes(block[i * 8..i * 8 + 8].try_into().unwrap());
        }
        let mut v = [0u64; 16];
        v[..8].copy_from_slice(h);
        v[8..].copy_from_slice(&IV);
        v[12] ^= t as u64;
        v[13] ^= (t >> 64) as u64;
        if last { v[14] = !v[14]; }
        let g = |v: &mut [u64; 16], a: usize, b: usize, c: usize, d: usize, x: u64, y: u64| {
            v[a] = v[a].wrapping_add(v[b]).wrapping_add(x); v[d] = (v[d] ^ v[a]).rotate_right(32);
            v[c] = v[c].wrapping_add(v[d]); v[b] = (v[b] ^ v[c]).rotate_right(24);
            v[a] = v[a].wrapping_add(v[b]).wrapping_add(y); v[d] = (v[d] ^ v[a]).rotate_right(16);
            v[c] = v[c].wrapping_add(v[d]); v[b] = (v[b] ^ v[c]).rotate_right(63);
        };
        for s in SIGMA.iter() {
            g(&mut v, 0, 4, 8, 12, m[s[0]], m[s[1]]); g(&mut v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
            g(&mut v, 2, 6, 10, 14, m[s[4]], m[s[5]]); g(&mut v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
            g(&mut v, 0, 5, 10, 15, m[s[8]], m[s[9]]); g(&mut v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
            g(&mut v, 2, 7, 8, 13, m[s[12]], m[s[13]]); g(&mut v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
        }
        for i in 0..8 { h[i] ^= v[i] ^ v[i + 8]; }
    };
    let n = data.len();
    let mut off = 0usize;
    while n - off > 128 {
        let block: [u8; 128] = data[off..off + 128].try_into().unwrap();
        off += 128;
        compress(&mut h, &block, off as u128, false);
    }
    let mut block = [0u8; 128];
    block[..n - off].copy_from_slice(&data[off..]);
    compress(&mut h, &block, n as u128, true);
    h[0]
}

/// buildings._hash01 of a tuple of a float and ints (repr((seed, a, b, ...))): a number in [0, 1).
pub fn py_hash01_fints(seed: f64, ints: &[i64]) -> f64 {
    let mut s = String::from("(");
    s.push_str(&py_float_repr(seed));
    for v in ints {
        s.push_str(", ");
        s.push_str(&v.to_string());
    }
    if ints.is_empty() {
        s.push(',');                            // (a one-element tuple: "(0.5,)")
    }
    s.push(')');
    blake2b_8(s.as_bytes()) as f64 / 18446744073709551616.0
}

/// Python's repr() of a str whose characters are all ASCII (CPython's unicode_repr: single quotes unless it holds a '
/// and no ", the backslash, \t \n \r and the other controls escaped); None for any other character (repr() asked).
fn py_ascii_str_repr(v: &str, out: &mut String) -> bool {
    if !v.is_ascii() {
        return false;
    }
    let quote = if v.contains('\'') && !v.contains('"') { '"' } else { '\'' };
    out.push(quote);
    for c in v.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => out.push_str(&format!("\\x{:02x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push(quote);
    true
}

/// buildings._hash01(*vals): BLAKE2b-64 of repr(vals) (the tuple's repr: ASCII str, int, bool and None items made
/// here as CPython writes them, any other item by its own repr(): a float's too, py_float_repr's shortest digits
/// are not always CPython's, 2208031614071659.3 for 2208031614071659.2), / 2^64.
/// The Python's repr + encode + hashlib per call was ~3 % of a first visit's far building tiles (version 242).
#[pyfunction(signature = (*vals))]
fn hash01(vals: &Bound<'_, pyo3::types::PyTuple>) -> PyResult<f64> {
    use pyo3::types::{PyBool, PyInt, PyString};
    let mut s = String::with_capacity(64);
    s.push('(');
    let n = vals.len();
    for (k, v) in vals.iter().enumerate() {
        if k > 0 {
            s.push_str(", ");
        }
        let mut done = false;
        if let Ok(t) = v.cast_exact::<PyString>() {
            done = py_ascii_str_repr(t.to_str()?, &mut s);
        } else if v.is_none() {
            s.push_str("None");
            done = true;
        } else if let Ok(b) = v.cast_exact::<PyBool>() {
            s.push_str(if b.is_true() { "True" } else { "False" });
            done = true;
        } else if v.is_exact_instance_of::<PyInt>() {
            if let Ok(i) = v.extract::<i64>() {
                s.push_str(&i.to_string());
                done = true;
            }
        }
        if !done {
            s.push_str(&v.repr()?.to_str()?.to_owned());
        }
    }
    if n == 1 {
        s.push(',');
    }
    s.push(')');
    Ok(blake2b_8(s.as_bytes()) as f64 / 18446744073709551616.0)
}

#[pyfunction]
fn hash01_test(seeds: Vec<f64>, ints: Vec<Vec<i64>>) -> (Vec<f64>, Vec<String>) {
    (seeds.iter().zip(&ints).map(|(&s, iv)| py_hash01_fints(s, iv)).collect(),
     seeds.iter().map(|&s| py_float_repr(s)).collect())
}

/// Python's float floor division x // y for finite y > 0 (CPython's float_floor_div: through fmod, not floor(x / y)).
fn py_floordiv(x: f64, y: f64) -> f64 {
    let m = x % y;
    let mut div = (x - m) / y;
    if m != 0.0 && ((y < 0.0) != (m < 0.0)) {
        div -= 1.0;
    }
    if div != 0.0 {
        let fd = div.floor();
        if div - fd > 0.5 { fd + 1.0 } else { fd }
    } else {
        0.0f64.copysign(x / y)
    }
}

/// buildings._walls (with _plain_wall_with_windows, _plain_strip, _band_v): each wall of the ring floor by floor as
/// quads, in the Python's order and float arithmetic (math.hypot: py_hypot, round(): half to even, _hash01: blake2b of
/// the repr). Returns (positions: 12 per quad, uvs: 8 per quad, material per quad: 0 the facade, 1 the shopfront,
/// 2 the window white). c: the constants (see buildings._walls). door_edge / front: -1 for none. vary / win_cells:
/// the night windows' cells (wall_cells). shop_edges: the walls (ring edges) a shop's ground floor faces a street on,
/// the others drawn as its upper floors (empty: every wall, as before 191; [-1]: none, a courtyard's). shop_band
/// (v0, v1, unit m): the shop floor from rows v0..v1 of its own sheet, a whole repeat per unit m (an office tower's
/// lobby, 197); None: the shop sheet's band shop_k.
/// building_walls with its P, UV and mid as numpy arrays (float64, float64, uint8), not lists: buildings.Mesh keeps
/// them as blocks (a Python float per number and numpy's conversion of the lists at the end were ~2 % of a road tile
/// set's CPU, Fells Point 2026-11-12). 240.
#[pyfunction]
#[pyo3(signature = (ring, z0, z_eave, wall, plain, band_k, bpt, good, floors, floor_h, shop, door_edge, door_pos,
                    roof_flat, seed, windows_false, front, lite, c, vary, win_cells, shop_edges=Vec::new(),
                    shop_band=None))]
#[allow(clippy::too_many_arguments)]
fn building_walls_np<'py>(py: Python<'py>, ring: PyReadonlyArray2<'py, f64>, z0: f64, z_eave: f64, wall: bool,
                          plain: bool, band_k: i64, bpt: i64, good: Vec<i64>, floors: i64, floor_h: f64, shop: bool,
                          door_edge: i64, door_pos: f64, roof_flat: bool, seed: f64, windows_false: bool, front: i64,
                          lite: bool, c: Vec<f64>, vary: Vec<(u8, i64, i64, i64)>, win_cells: Vec<(f64, f64)>,
                          shop_edges: Vec<i64>, shop_band: Option<(f64, f64, f64)>)
                          -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<u8>>)> {
    let (p, uv, mid) = building_walls(py, ring, z0, z_eave, wall, plain, band_k, bpt, good, floors, floor_h, shop,
                                      door_edge, door_pos, roof_flat, seed, windows_false, front, lite, c, vary,
                                      win_cells, shop_edges, shop_band)?;
    Ok((p.into_pyarray(py), uv.into_pyarray(py), mid.into_pyarray(py)))
}

#[pyfunction]
#[pyo3(signature = (ring, z0, z_eave, wall, plain, band_k, bpt, good, floors, floor_h, shop, door_edge, door_pos,
                    roof_flat, seed, windows_false, front, lite, c, vary, win_cells, shop_edges=Vec::new(),
                    shop_band=None))]
#[allow(clippy::too_many_arguments)]
fn building_walls(py: Python<'_>, ring: PyReadonlyArray2<'_, f64>, z0: f64, z_eave: f64, wall: bool, plain: bool,
                  band_k: i64, bpt: i64, good: Vec<i64>, floors: i64, floor_h: f64, shop: bool, door_edge: i64,
                  door_pos: f64, roof_flat: bool, seed: f64, windows_false: bool, front: i64, lite: bool, c: Vec<f64>,
                  vary: Vec<(u8, i64, i64, i64)>, win_cells: Vec<(f64, f64)>, shop_edges: Vec<i64>,
                  shop_band: Option<(f64, f64, f64)>)
                  -> PyResult<(Vec<f64>, Vec<f64>, Vec<u8>)> {
    if c.len() != 18 {
        return Err(pyo3::exceptions::PyValueError::new_err("building_walls: 18 constants"));
    }
    let r = ring.as_array();
    let pts: Vec<(f64, f64)> = (0..r.nrows()).map(|i| (r[[i, 0]], r[[i, 1]])).collect();
    let (siding_uv, tile_px, foundation, bands, shop_k, shop_bpt, door_gap, plain_strip) =
        (c[0], c[1], c[2], c[3], c[4] as i64, c[5] as i64, c[6], c[7]);
    let (gf_shop, win_out, house_bay) = (c[8], c[9], c[10]);
    let (wu0, wu1, wv0, wv1, win_w, win_h, win_sill) = (c[11], c[12], c[13], c[14], c[15], c[16], c[17]);
    Ok(py.detach(|| {
        let mut pp: Vec<f64> = Vec::new();
        let mut uv: Vec<f64> = Vec::new();
        let mut mid: Vec<u8> = Vec::new();
        // (each quad's wall, floor and laid-over window: wall_cells' keys)
        let (cur_wall, cur_floor, cur_win) = (Cell::new(0i64), Cell::new(0i64), Cell::new(0i64));
        let mut keys: Vec<(i64, i64, i64)> = Vec::new();
        let mut quad = |p: [(f64, f64, f64); 4], t: [(f64, f64); 4], m: u8| {
            for q in p.iter() { pp.push(q.0); pp.push(q.1); pp.push(q.2); }
            for q in t.iter() { uv.push(q.0); uv.push(q.1); }
            mid.push(m);
            keys.push((cur_wall.get(), cur_floor.get(), cur_win.get()));
        };
        let band_v = |k: i64| {
            let eps = 1.5 / 1024.0;
            (1.0 - (k + 1) as f64 / bands + eps, 1.0 - k as f64 / bands - eps)
        };
        let rnd = |x: f64| x.round_ties_even() as i64;
        // _plain_strip
        let strip = |quad: &mut dyn FnMut([(f64, f64, f64); 4], [(f64, f64); 4], u8), pa: (f64, f64), pb: (f64, f64),
                     za: f64, zb: f64, bpt: i64, bay_w: f64, v0: f64, v1: f64, m: u8, whole: bool| {
            let (ax, ay, bx, by) = (pa.0, pa.1, pb.0, pb.1);
            let (dx, dy) = (bx - ax, by - ay);
            let l = py_hypot(dx, dy);
            if l < 1e-3 {
                return;
            }
            let (cc, h) = (1.0 / bpt as f64, 0.5 * plain_strip / bpt as f64);
            let sw = (plain_strip * bay_w).max(0.1);
            let sw = if 0.1 > plain_strip * bay_w { 0.1 } else { sw };
            let n = if whole { 1 } else { rnd(l / sw).max(1) };
            for j in 0..n {
                let (t0, t1) = (j as f64 / n as f64, (j + 1) as f64 / n as f64);
                let (qax, qay, qbx, qby) = (ax + dx * t0, ay + dy * t0, ax + dx * t1, ay + dy * t1);
                quad([(qax, qay, za), (qbx, qby, za), (qbx, qby, zb), (qax, qay, zb)],
                     [(cc - h, v0), (cc + h, v0), (cc + h, v1), (cc - h, v1)], m);
            }
        };
        let n = pts.len();
        for i in 0..n {
            let (a, b) = (pts[i], pts[(i + 1) % n]);
            let l = py_hypot(b.0 - a.0, b.1 - a.1);
            if l < 0.05 {
                continue;
            }
            cur_wall.set(i as i64);
            cur_floor.set(-1);
            if wall {
                // _plain_wall_with_windows
                let su = siding_uv;
                quad([(a.0, a.1, z0), (b.0, b.1, z0), (b.0, b.1, z_eave), (a.0, a.1, z_eave)],
                     [(0.0, z0 / su), (l / su, z0 / su), (l / su, z_eave / su), (0.0, z_eave / su)], 0);
                if windows_false {
                    if front >= 0 && front == i as i64 && l > 4.0 {
                        let d = ((b.0 - a.0) / l, (b.1 - a.1) / l);
                        let out = (d.1 * win_out, -d.0 * win_out);
                        let base = z_eave - floors as f64 * floor_h;
                        let zt = (base + gf_shop).min(z_eave - 0.6);
                        let zt = if z_eave - 0.6 < base + gf_shop { z_eave - 0.6 } else { base + gf_shop };
                        let nbs = rnd(l * 0.7 / (tile_px / shop_bpt as f64)).max(1);
                        let (v0, v1) = band_v(shop_k);
                        let (s15, s85) = (l * 0.15, l * 0.85);
                        let p = (a.0 + d.0 * s15 + out.0, a.1 + d.1 * s15 + out.1);
                        let q = (a.0 + d.0 * s85 + out.0, a.1 + d.1 * s85 + out.1);
                        let un = nbs as f64 / shop_bpt as f64;
                        let _ = zt;
                        let ztop = if z_eave - 0.6 < base + gf_shop { z_eave - 0.6 } else { base + gf_shop };
                        quad([(p.0, p.1, base), (q.0, q.1, base), (q.0, q.1, ztop), (p.0, p.1, ztop)],
                             [(0.0, v0), (un, v0), (un, v1), (0.0, v1)], 1);
                    }
                    continue;
                }
                let nb = py_floordiv(l, house_bay) as i64;
                if nb < 1 || l < 2.0 {
                    continue;
                }
                let d = ((b.0 - a.0) / l, (b.1 - a.1) / l);
                let out = (d.1 * win_out, -d.0 * win_out);
                let base = z_eave - floors as f64 * floor_h;
                for f in 0..floors {
                    cur_floor.set(f);
                    let zf = base + f as f64 * floor_h + win_sill;
                    if zf + win_h > z_eave - 0.2 {
                        continue;
                    }
                    for k in 0..nb {
                        if f == 0 && nb % 2 == 1 && k == nb / 2 {
                            continue;
                        }
                        cur_win.set(k);
                        let s = l * (k as f64 + 0.5) / nb as f64;
                        let cc = (a.0 + d.0 * s + out.0, a.1 + d.1 * s + out.1);
                        let hw = (d.0 * win_w / 2.0, d.1 * win_w / 2.0);
                        let p = (cc.0 - hw.0, cc.1 - hw.1);
                        let q = (cc.0 + hw.0, cc.1 + hw.1);
                        quad([(p.0, p.1, zf), (q.0, q.1, zf), (q.0, q.1, zf + win_h), (p.0, p.1, zf + win_h)],
                             [(wu0, wv0), (wu1, wv0), (wu1, wv1), (wu0, wv1)], 2);
                    }
                }
                continue;
            }
            let (ax, ay, bx, by) = (a.0, a.1, b.0, b.1);
            if plain {
                let u1 = l / siding_uv;
                quad([(ax, ay, z0), (bx, by, z0), (bx, by, z_eave), (ax, ay, z_eave)],
                     [(0.0, z0 / siding_uv), (u1, z0 / siding_uv), (u1, z_eave / siding_uv), (0.0, z_eave / siding_uv)], 0);
                continue;
            }
            let bay = tile_px / bpt as f64;
            let nb = rnd(l / bay);
            let u1 = if nb >= 1 { nb as f64 / bpt as f64 } else { 0.02 * l };
            let base = z_eave - floors as f64 * floor_h;
            let mut za = z0;
            if base - z0 > foundation + 0.4 {
                let (pv0, pv1) = band_v(band_k);
                let hp = (base - 0.3) - z0;
                let fh = if floor_h > 1e-3 { floor_h } else { 1e-3 };
                let fh = if 1e-3 > floor_h { 1e-3 } else { fh };
                let ratio = hp / fh;
                let ratio = if ratio < 1.0 { ratio } else { 1.0 };
                strip(&mut quad, a, b, z0, base - 0.3, bpt, bay, pv0, pv0 + (pv1 - pv0) * ratio, 0, lite);
                za = base - 0.3;
            }
            for f in 0..floors {
                cur_floor.set(f);
                let zb = if f == floors - 1 { z_eave } else { base + (f + 1) as f64 * floor_h };
                let (m, bk, uu);
                if f == 0 && shop && (shop_edges.is_empty() || shop_edges.contains(&(i as i64))) {
                    m = 1u8;
                    bk = shop_k;
                    if let Some((_, _, unit)) = shop_band {     // (its own sheet: whole repeats of unit m)
                        let nbs = rnd(l / unit).max(1);
                        uu = if l > 2.0 { nbs as f64 } else { 0.02 * l };
                    } else {
                        let nbs = rnd(l / (tile_px / shop_bpt as f64)).max(1);
                        uu = if l > 2.0 { nbs as f64 / shop_bpt as f64 } else { 0.02 * l };
                    }
                } else {
                    m = 0u8;
                    bk = band_k;
                    uu = u1;
                    if !good.is_empty() && nb >= 1 && !lite {
                        let (v0, v1) = band_v(bk);
                        let mut dk: i64 = -1;
                        if f == 0 && door_edge >= 0 && door_edge == i as i64 && roof_flat {
                            dk = (nb - 1).min((door_pos / l * nb as f64).trunc() as i64);
                        }
                        let (dx, dy) = (bx - ax, by - ay);
                        for k in 0..nb {
                            let hsh = py_hash01_fints(seed, &[i as i64, f, k]);
                            let g = good[(hsh * good.len() as f64).trunc() as usize];
                            let (t0, t1) = (k as f64 / nb as f64, (k + 1) as f64 / nb as f64);
                            let (pa, pb) = ((ax + dx * t0, ay + dy * t0), (ax + dx * t1, ay + dy * t1));
                            if k == dk {
                                strip(&mut quad, pa, pb, za, zb, bpt, bay, v0, v1, m, false);
                                continue;
                            }
                            let (g0, g1) = (g as f64 / bpt as f64, (g + 1) as f64 / bpt as f64);
                            quad([(pa.0, pa.1, za), (pb.0, pb.1, za), (pb.0, pb.1, zb), (pa.0, pa.1, zb)],
                                 [(g0, v0), (g1, v0), (g1, v1), (g0, v1)], m);
                        }
                        za = zb;
                        continue;
                    }
                }
                let (v0, v1) = match shop_band {
                    Some((sv0, sv1, _)) if m == 1 => (sv0, sv1),
                    _ => band_v(bk),
                };
                let has_door = f == 0 && roof_flat && door_edge >= 0 && door_edge == i as i64;
                if has_door && door_gap < door_pos && door_pos < l - door_gap {
                    let (mut s0, mut s1) = (door_pos - door_gap, door_pos + door_gap);
                    if nb >= 1 {
                        let bw = l / nb as f64;
                        let f0 = (s0 / bw).floor() * bw;
                        let f1 = (s1 / bw).ceil() * bw;
                        s0 = if f0 > 0.0 { f0 } else { 0.0 };
                        s1 = if f1 < l { f1 } else { l };
                    }
                    for (ta, tb) in [(0.0, s0), (s1, l)] {
                        if tb - ta < 1e-3 {
                            continue;
                        }
                        let (fa, fb) = (ta / l, tb / l);
                        let pa = (ax + (bx - ax) * fa, ay + (by - ay) * fa);
                        let pb = (ax + (bx - ax) * fb, ay + (by - ay) * fb);
                        quad([(pa.0, pa.1, za), (pb.0, pb.1, za), (pb.0, pb.1, zb), (pa.0, pa.1, zb)],
                             [(uu * ta / l, v0), (uu * tb / l, v0), (uu * tb / l, v1), (uu * ta / l, v1)], m);
                    }
                    let (fa, fb) = (s0 / l, s1 / l);
                    let pa = (ax + (bx - ax) * fa, ay + (by - ay) * fa);
                    let pb = (ax + (bx - ax) * fb, ay + (by - ay) * fb);
                    strip(&mut quad, pa, pb, za, zb, bpt, bay, v0, v1, m, lite);
                    za = zb;
                    continue;
                }
                quad([(ax, ay, za), (bx, by, za), (bx, by, zb), (ax, ay, zb)],
                     [(0.0, v0), (uu, v0), (uu, v1), (0.0, v1)], m);
                za = zb;
            }
        }
        drop(quad);
        if vary.is_empty() && win_cells.is_empty() {
            return (pp, uv, mid);
        }
        wall_cells(&pp, &uv, &mid, &keys, seed, &vary, &win_cells, lite, bands)
    }))
}

/// A number in [0, n) hashed from a building's seed and a wall, floor and bay (or window) of it: the same in every
/// build and every tile it is in (#916 hashed a quad's corner: a building drawn in a near and a far tile's own frames
/// would have lit other windows in each).
fn cell_pick(seed: f64, key: (i64, i64, i64), n: i64) -> i64 {
    let mut h = seed.to_bits() ^ 0x165667B19E3779F9;
    for v in [key.0, key.1, key.2] {
        h = (h ^ v as u64).wrapping_mul(0x9E3779B97F4A7C15);
        h ^= h >> 31;
    }
    h = h.wrapping_mul(0xBF58476D1CE4E5B9);
    h ^= h >> 29;
    (h % n.max(1) as u64) as i64
}

/// building_walls' night windows (buildings.WIN_CELLS): each floor's quad of a band in vary ((material slot, band,
/// bays per sheet, run)) starts at a cell of the band hashed from the building's seed, its wall, floor and first bay
/// (keys: each quad's wall, floor, laid-over window) (whole bays: the same windows by day); not lite, a floor wider
/// than run bays is cut into runs, each from its own cell (a run going on where the one before it ended joins it);
/// lite (far tiles), a floor stays one quad (its first run's cell: near and far tiles agree there). A laid-over window
/// (slot 2) takes one of win_cells (u0, u1). Only UVs change, and the corners of a floor cut into runs.
#[allow(clippy::too_many_arguments)]
fn wall_cells(pp: &[f64], uv: &[f64], mid: &[u8], keys: &[(i64, i64, i64)], seed: f64, vary: &[(u8, i64, i64, i64)],
              win_cells: &[(f64, f64)], lite: bool, bands: f64) -> (Vec<f64>, Vec<f64>, Vec<u8>) {
    let eps = 1.5 / 1024.0;
    let (mut op, mut ou, mut om) = (Vec::with_capacity(pp.len()), Vec::with_capacity(uv.len()),
                                    Vec::with_capacity(mid.len()));
    for (qi, &m) in mid.iter().enumerate() {
        let p = &pp[qi * 12..qi * 12 + 12];
        let t = &uv[qi * 8..qi * 8 + 8];
        let (wl, fl, wk) = keys[qi];
        if m == 2 && !win_cells.is_empty() {
            let (c0, c1) = win_cells[cell_pick(seed, (wl, fl, wk), win_cells.len() as i64) as usize];
            op.extend_from_slice(p);
            ou.extend_from_slice(&[c0, t[1], c1, t[3], c1, t[5], c0, t[7]]);
            om.push(m);
            continue;
        }
        let band = vary.iter().find(|&&(slot, k, _, _)| {
            slot == m && (t[1] - (1.0 - (k + 1) as f64 / bands + eps)).abs() < 1e-6
                && (t[5] - (1.0 - k as f64 / bands - eps)).abs() < 1e-6
        });
        let (bpt, run) = match band { Some(&(_, _, n, r)) if n > 0 => (n, r.max(1)), _ => (0, 1) };
        let (u0, span) = (t[0] * bpt as f64, (t[2] - t[0]) * bpt as f64);
        let nb = span.round_ties_even() as i64;
        if bpt == 0 || (u0 - u0.round_ties_even()).abs() > 1e-6 || (span - nb as f64).abs() > 1e-6 || nb < 1 {
            op.extend_from_slice(p);
            ou.extend_from_slice(t);
            om.push(m);
            continue;
        }
        let run = if lite { nb } else { run };
        let k0 = u0.round_ties_even() as i64;               // (its first bay from the wall's start: a door's gap)
        let (ax, ay, za, bx, by, zb) = (p[0], p[1], p[2], p[3], p[4], p[8]);
        let mut emit = |s0: i64, len: i64, off: i64| {
            if len == nb {
                op.extend_from_slice(p);
            } else {
                let (fa, fb) = (s0 as f64 / nb as f64, (s0 + len) as f64 / nb as f64);
                let (pax, pay) = (ax + (bx - ax) * fa, ay + (by - ay) * fa);
                let (pbx, pby) = (ax + (bx - ax) * fb, ay + (by - ay) * fb);
                op.extend_from_slice(&[pax, pay, za, pbx, pby, za, pbx, pby, zb, pax, pay, zb]);
            }
            let (ua, ub) = (off as f64 / bpt as f64, (off + len) as f64 / bpt as f64);
            ou.extend_from_slice(&[ua, t[1], ub, t[3], ub, t[5], ua, t[7]]);
            om.push(m);
        };
        // (the group: its first bay, bays, cell)
        let mut g: Option<(i64, i64, i64)> = None;
        let mut s = 0i64;
        while s < nb {
            let len = run.min(nb - s);
            let off = cell_pick(seed, (wl, fl, (k0 + s) * 4 + m as i64), bpt);
            g = match g {
                Some((g0, gl, go)) if (go + gl) % bpt == off => Some((g0, gl + len, go)),
                Some((g0, gl, go)) => {
                    emit(g0, gl, go);
                    Some((s, len, off))
                }
                None => Some((s, len, off)),
            };
            s += len;
        }
        if let Some((g0, gl, go)) = g {
            emit(g0, gl, go);
        }
    }
    (op, ou, om)
}

/// buildings.triangulate: ear clipping of the counter-clockwise simple ring p (n, 2), (n - 2, 3) indices into p (fewer if
/// the ring is not simple: the rest is left out); the Python's order, tests and float arithmetic exactly (its loops were
/// a large part of a far buildings tile's roofs and floors, 2026-10-26).
#[pyfunction]
fn triangulate<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>) -> Bound<'py, PyArray2<i64>> {
    let a = p.as_array();
    let n = a.nrows();
    let pts: Vec<(f64, f64)> = (0..n).map(|i| (a[[i, 0]], a[[i, 1]])).collect();
    let out = py.detach(|| ear_clip(&pts));
    let flat: Vec<i64> = out.iter().flat_map(|t| t.iter().copied()).collect();
    numpy::ndarray::Array2::from_shape_vec((out.len(), 3), flat).unwrap().into_pyarray(py)
}

/// triangulate's ear clipping (also the sidewalks' corner slabs: sidewalks.rs).
pub(crate) fn ear_clip(pts: &[(f64, f64)]) -> Vec<[i64; 3]> {
    let n = pts.len();
    let cross = |a: (f64, f64), b: (f64, f64), c: (f64, f64)| (b.0 - a.0) * (c.1 - a.1) - (b.1 - a.1) * (c.0 - a.0);
    let mut idx: Vec<usize> = (0..n).collect();
    let mut out: Vec<[i64; 3]> = Vec::new();
    let mut guard = 0usize;
    while idx.len() > 3 && guard < 4 * n * n {
        guard += 1;
        let m = idx.len();
        let mut found = false;
        for k in 0..m {
            let (i0, i1, i2) = (idx[(k + m - 1) % m], idx[k], idx[(k + 1) % m]);
            let (pa, pb, pc) = (pts[i0], pts[i1], pts[i2]);
            if cross(pa, pb, pc) <= 1e-12 {
                continue;
            }
            let mut ear = true;
            for &j in &idx {
                if j == i0 || j == i1 || j == i2 {
                    continue;
                }
                let q = pts[j];
                if cross(pa, pb, q) >= 0.0 && cross(pb, pc, q) >= 0.0 && cross(pc, pa, q) >= 0.0 {
                    ear = false;
                    break;
                }
            }
            if ear {
                out.push([i0 as i64, i1 as i64, i2 as i64]);
                idx.remove(k);
                found = true;
                break;
            }
        }
        if !found {
            break;
        }
    }
    if idx.len() == 3 {
        out.push([idx[0] as i64, idx[1] as i64, idx[2] as i64]);
    }
    out
}

/// buildings.clean_ring's simplification: the ring (n, 2) without its closing point (np.allclose), its nearly collinear
/// or duplicate vertices dropped (every other candidate per round, up to 8 rounds; tol x 1.6 while more than
/// max_verts are left), in numpy's float arithmetic; None when fewer than 3 are left. (Its orientation stays in Python.)
#[pyfunction]
fn clean_ring_core<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, tol: f64, max_verts: usize)
                        -> Option<Bound<'py, PyArray2<f64>>> {
    let a = p.as_array();
    let mut pts: Vec<(f64, f64)> = (0..a.nrows()).map(|i| (a[[i, 0]], a[[i, 1]])).collect();
    let got = py.detach(|| {
        if pts.len() > 1 {
            let ((ax, ay), (bx, by)) = (pts[0], pts[pts.len() - 1]);
            if (ax - bx).abs() <= 1e-08 + 1e-05 * bx.abs() && (ay - by).abs() <= 1e-08 + 1e-05 * by.abs() {
                pts.pop();
            }
        }
        let mut tol = tol;
        for _ in 0..8 {
            let n = pts.len();
            if n < 3 {
                return None;
            }
            let mut drop = vec![false; n];
            let mut any = false;
            for i in 0..n {
                let prev = pts[(i + n - 1) % n];
                let nxt = pts[(i + 1) % n];
                let (dx, dy) = (nxt.0 - prev.0, nxt.1 - prev.1);
                let l = dx.dhypot(dy);
                let off = (dx * (pts[i].1 - prev.1) - dy * (pts[i].0 - prev.0)).abs() / l.max(1e-9);
                let near = (pts[i].0 - prev.0).dhypot(pts[i].1 - prev.1) < 1e-3;
                if off < tol || near {
                    drop[i] = true;
                    any = true;
                }
            }
            if !any {
                if n <= max_verts {
                    break;
                }
                tol *= 1.6;
                continue;
            }
            let mut k = 0usize;             // every other candidate (idx[::2]) goes
            let mut keep = Vec::with_capacity(n);
            for i in 0..n {
                if drop[i] {
                    if k % 2 == 1 { keep.push(pts[i]); }
                    k += 1;
                } else {
                    keep.push(pts[i]);
                }
            }
            pts = keep;
        }
        if pts.len() < 3 { None } else { Some(pts) }
    });
    got.map(|v| {
        let flat: Vec<f64> = v.iter().flat_map(|&(x, y)| [x, y]).collect();
        numpy::ndarray::Array2::from_shape_vec((v.len(), 2), flat).unwrap().into_pyarray(py)
    })
}

/// buildings.oriented_box's search: along which edge of ring p (n, 2) the rectangle around it is smallest, the first
/// such edge: (ux, uy, vx, vy, amin, amax, bmin, bmax) in the Python's float arithmetic (math.hypot: py_hypot), or None
/// when every edge is shorter than 1e-6.
#[pyfunction]
fn oriented_box_core(py: Python<'_>, p: PyReadonlyArray2<'_, f64>) -> Option<(f64, f64, f64, f64, f64, f64, f64, f64)> {
    let a = p.as_array();
    let pts: Vec<(f64, f64)> = (0..a.nrows()).map(|i| (a[[i, 0]], a[[i, 1]])).collect();
    py.detach(|| {
        let n = pts.len();
        let mut best: Option<(f64, (f64, f64, f64, f64, f64, f64, f64, f64))> = None;
        for i in 0..n {
            let (x0, y0) = pts[i];
            let (x1, y1) = pts[(i + 1) % n];
            let (ex, ey) = (x1 - x0, y1 - y0);
            let l = py_hypot(ex, ey);
            if l < 1e-6 {
                continue;
            }
            let (ux, uy) = (ex / l, ey / l);
            let (vx, vy) = (-uy, ux);
            let (mut amin, mut amax, mut bmin, mut bmax) = (f64::INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::NEG_INFINITY);
            for &(x, y) in &pts {
                let av = x * ux + y * uy;
                let bv = x * vx + y * vy;
                if av < amin { amin = av; }
                if av > amax { amax = av; }
                if bv < bmin { bmin = bv; }
                if bv > bmax { bmax = bv; }
            }
            let area = (amax - amin) * (bmax - bmin);
            if best.map_or(true, |b| area < b.0) {
                best = Some((area, (ux, uy, vx, vy, amin, amax, bmin, bmax)));
            }
        }
        best.map(|b| b.1)
    })
}

/// bilinear_grid on the mosaic of tiles (ny x nx tiles of tile x tile pixels, row-major: tiles[r * nx + c] is the
/// mosaic's block at row r, column c) without building it: each corner pixel read from its own tile (dem.sample copied
/// every call's tiles into a new mosaic, ~2 s per 16 city road tiles, 2026-10-26). The same clamps and arithmetic.
#[pyfunction]
fn bilinear_tiles<'py>(
    py: Python<'py>,
    tiles: Vec<PyReadonlyArray2<'py, f32>>,
    nx: usize,
    tile: usize,
    fx: PyReadonlyArray1<'py, f64>,
    fy: PyReadonlyArray1<'py, f64>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    if nx == 0 || tile == 0 || tiles.is_empty() || tiles.len() % nx != 0 {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_tiles: tiles must fill ny x nx"));
    }
    let ny = tiles.len() / nx;
    let ts: Vec<_> = tiles.iter().map(|t| t.as_array()).collect();
    if ts.iter().any(|t| t.shape()[0] != tile || t.shape()[1] != tile) {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_tiles: every tile must be tile x tile"));
    }
    let (h, w) = (ny * tile, nx * tile);
    if h < 2 || w < 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_tiles: the mosaic needs 2 x 2 pixels"));
    }
    let (xs, ys) = (fx.as_array(), fy.as_array());
    if xs.len() != ys.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bilinear_tiles: fx and fy differ in length"));
    }
    let ts: Vec<_> = ts.into_iter().map(Some).collect();
    let out = py.detach(|| demsample::bilinear_mosaic(&ts, nx, tile, xs, ys))
        .map_err(|_| pyo3::exceptions::PyValueError::new_err("bilinear_tiles: a pixel outside the tiles"))?;
    Ok(out.into_pyarray(py))
}

fn terrarium_value(r: u8, g: u8, b: u8) -> f32 {
    r as f32 * 256.0 + g as f32 + b as f32 / 256.0 - 32768.0
}

/// dem.decode_terrarium's arithmetic on the decoded image (h, w, 3|4 uint8): R * 256 + G + B / 256 - 32768 in float32,
/// in numpy's order, without the RGB conversion and float temporaries.
#[pyfunction]
fn terrarium_heights<'py>(py: Python<'py>, img: PyReadonlyArray3<'py, u8>) -> Bound<'py, PyArray2<f32>> {
    let a = img.as_array();
    let out = py.detach(|| {
        numpy::ndarray::Array2::from_shape_fn((a.shape()[0], a.shape()[1]), |(y, x)| {
            terrarium_value(a[[y,x,0]], a[[y,x,1]], a[[y,x,2]])
        })
    });
    out.into_pyarray(py)
}

/// colormatch._rf_pass in place: X (rows, cols, ch) float32 filtered along axis 1, forward then backward, with the
/// link weight f = 0 where cut_prev[r, c] (no link between c - 1 and c), else a; numpy's float32 operations in order.
#[pyfunction]
fn rf_pass(py: Python<'_>, mut x: numpy::PyReadwriteArray3<'_, f32>, cut_prev: PyReadonlyArray2<'_, bool>, a: f64) {
    let cut = cut_prev.as_array();
    let xa = x.as_array_mut();
    py.detach(|| colormatch::rf_pass(xa, cut, a as f32));
}

/// colormatch._vmedian: the lower median over axis 0 of X (K, h, w) float32 of the entries with ok (K, h, w), the
/// (n - 1) // 2-th smallest of them (n: (h, w) counts), 0 where there are none.
#[pyfunction]
fn vmedian<'py>(py: Python<'py>, x: PyReadonlyArray3<'py, f32>, ok: PyReadonlyArray3<'py, bool>,
                n: PyReadonlyArray2<'py, i64>) -> Bound<'py, PyArray2<f32>> {
    let (xa, oa, na) = (x.as_array(), ok.as_array(), n.as_array());
    let out = py.detach(|| {
        let (k, h, w) = (xa.shape()[0], xa.shape()[1], xa.shape()[2]);
        let mut buf = vec![0f32; k];
        numpy::ndarray::Array2::from_shape_fn((h, w), |(y, x_)| {
            for i in 0..k {
                buf[i] = if oa[[i, y, x_]] { xa[[i, y, x_]] } else { f32::INFINITY };
            }
            buf.sort_by(|p, q| p.partial_cmp(q).unwrap_or(std::cmp::Ordering::Equal));
            let idx = ((na[[y, x_]] - 1).div_euclid(2)).max(0) as usize;
            let mut m = buf[0];
            for kk in 1..=(k - 1) / 2 {
                if idx == kk {
                    m = buf[kk];
                }
            }
            if m.is_finite() { m } else { 0.0 }
        })
    });
    out.into_pyarray(py)
}

/// The lower median of `v[..k]` entries with `ok`, as colormatch._vmedian (idx = (n - 1) // 2 among the sorted
/// ok values, 0 when there are none).
fn lower_median(v: &[f32], ok: &[bool], n: i64, buf: &mut [f32]) -> f32 {
    let k = v.len();
    // a stable insertion sort (k is 5): the order sort_by gives
    for i in 0..k {
        let x = if ok[i] { v[i] } else { f32::INFINITY };
        let mut j = i;
        while j > 0 && buf[j - 1] > x {
            buf[j] = buf[j - 1];
            j -= 1;
        }
        buf[j] = x;
    }
    let idx = ((n - 1).div_euclid(2)).max(0) as usize;
    let mut m = buf[0];
    for kk in 1..=(k - 1) / 2 {
        if idx == kk {
            m = buf[kk];
        }
    }
    if m.is_finite() { m } else { 0.0 }
}

/// colormatch.detect_seams, one rotation's step test on the rotated weights and weighted log channels
/// (arrs [7, H, W] float32: w, then USGS r g b, then S2 r g b, each times w): the band sums each side of every
/// candidate line (float64 cumulative sums as numpy's), the per-segment steps, their lower medians over the
/// `offs` segments, the agreement and the S2 gate. Returns (score [H, W], Dm [3, H, W]) as the numpy code, bit
/// for bit, without its ~40 full-size temporaries.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn seam_pass<'py>(py: Python<'py>, arrs: PyReadonlyArray3<'py, f32>, half: i64, depth: i64, offs: Vec<i64>,
                  full: f64, gate: f32, agree_frac: f64, min_valid: i64)
                  -> (Bound<'py, PyArray2<f32>>, Bound<'py, numpy::PyArray3<f32>>) {
    let view = arrs.as_array();
    let (nch, h, w) = (view.shape()[0], view.shape()[1], view.shape()[2]);
    assert!(nch == 7);
    let a = arrs.as_slice().expect("contiguous");
    let (score, dm) = py.detach(|| {
        let clip = |v: i64, hi: usize| v.clamp(0, hi as i64) as usize;
        let hi_x: Vec<usize> = (0..w as i64).map(|i| clip(i + half + 1, w)).collect();
        let lo_x: Vec<usize> = (0..w as i64).map(|i| clip(i - half, w)).collect();
        let b1: Vec<usize> = (0..h as i64).map(|j| clip(j + depth + 1, h)).collect();
        let b0: Vec<usize> = (0..h as i64).map(|j| clip(j + 1, h)).collect();
        let a1: Vec<usize> = (0..h as i64).map(|j| clip(j, h)).collect();
        let a0: Vec<usize> = (0..h as i64).map(|j| clip(j - depth, h)).collect();
        // per channel: the band sums below (b) and above (a) each line, as numpy's cumsum differences
        let mut c = vec![0f64; w + 1];
        let mut cy = vec![0f64; (h + 1) * w];
        let mut band = |ch: usize, b: &mut [f64], at: &mut [f64]| {
            for y in 0..h {
                let row = &a[(ch * h + y) * w..(ch * h + y + 1) * w];
                c[0] = 0.0;
                for x in 0..w {
                    c[x + 1] = c[x] + row[x] as f64;
                }
                for i in 0..w {
                    let s = c[hi_x[i]] - c[lo_x[i]];
                    cy[(y + 1) * w + i] = cy[y * w + i] + s;
                }
            }
            for j in 0..h {
                for i in 0..w {
                    b[j * w + i] = cy[b1[j] * w + i] - cy[b0[j] * w + i];
                    at[j * w + i] = cy[a1[j] * w + i] - cy[a0[j] * w + i];
                }
            }
        };
        let mut wb = vec![0f64; h * w];
        let mut wa = vec![0f64; h * w];
        band(0, &mut wb, &mut wa);
        // the per-segment steps (float32) and the segments with enough weight both sides
        let mut ok = vec![false; h * w];
        for p in 0..h * w {
            ok[p] = wb[p] > full && wa[p] > full;
            wb[p] = 1.0 / wb[p].max(1e-3);
            wa[p] = 1.0 / wa[p].max(1e-3);
        }
        let mut dseg = vec![0f32; 6 * h * w];
        let mut bs = vec![0f64; h * w];
        let mut as_ = vec![0f64; h * w];
        for ch in 0..6 {
            band(ch + 1, &mut bs, &mut as_);
            let d = &mut dseg[ch * h * w..(ch + 1) * h * w];
            for p in 0..h * w {
                d[p] = ((bs[p] * wb[p]) - (as_[p] * wa[p])) as f32;
            }
        }
        let k = offs.len();
        let mut score = numpy::ndarray::Array2::<f32>::zeros((h, w));
        let mut dm = numpy::ndarray::Array3::<f32>::zeros((3, h, w));
        let mut oks = vec![false; k];
        let mut dl = vec![[0f32; 3]; k];
        let mut ds = vec![[0f32; 3]; k];
        let mut col = vec![0f32; k];
        let mut buf = vec![0f32; k];
        for y in 0..h {
            for x in 0..w {
                let mut nvalid = 0i64;
                for (kk, &o) in offs.iter().enumerate() {
                    let xs = x as i64 + o;
                    if xs >= 0 && (xs as usize) < w {
                        let p = y * w + xs as usize;
                        oks[kk] = ok[p];
                        for ch in 0..3 {
                            dl[kk][ch] = dseg[ch * h * w + p] - dseg[(ch + 3) * h * w + p];
                            ds[kk][ch] = dseg[(ch + 3) * h * w + p];
                        }
                    } else {
                        oks[kk] = false;
                        dl[kk] = [0.0; 3];
                        ds[kk] = [0.0; 3];
                    }
                    if oks[kk] {
                        nvalid += 1;
                    }
                }
                let mut m = [0f32; 3];
                let mut msm = [0f32; 3];
                for ch in 0..3 {
                    for kk in 0..k {
                        col[kk] = dl[kk][ch];
                    }
                    m[ch] = lower_median(&col, &oks, nvalid, &mut buf);
                    for kk in 0..k {
                        col[kk] = ds[kk][ch];
                    }
                    msm[ch] = lower_median(&col, &oks, nvalid, &mut buf);
                }
                let nm = (m[0] * m[0] + m[1] * m[1] + m[2] * m[2]).sqrt();
                let mut agree = 0i64;
                for kk in 0..k {
                    let d = dl[kk];
                    let nk = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
                    let cos = (d[0] * m[0] + d[1] * m[1] + d[2] * m[2]) / (nk * nm).max(1e-6f32);
                    if cos > 0.7f32 && nk > 0.5f32 * nm && oks[kk] {
                        agree += 1;
                    }
                }
                let cons = nvalid >= min_valid && (agree as f64) >= agree_frac * nvalid as f64;
                let nsm = (msm[0] * msm[0] + msm[1] * msm[1] + msm[2] * msm[2]).sqrt();
                let g = (1.0f32 - (nsm - 0.03f32).max(0.0) / (gate * nm + 1e-3f32)).clamp(0.0, 1.0);
                score[[y, x]] = nm * (if cons { 1.0f32 } else { 0.0 }) * g;
                for ch in 0..3 {
                    dm[[ch, y, x]] = m[ch];
                }
            }
        }
        (score, dm)
    });
    (score.into_pyarray(py), dm.into_pyarray(py))
}

/// farfield.view_distance for many tiles: bboxes (n, 4) [x0, y0, x1, y1]; the horizontal distance from (px, py) to
/// each footprint, times `penalty` when the tile's centre is outside the view cone (cone = [cx, cy, fx, fy, cosmax]
/// with a unit forward; empty: no cone) and farther from the camera than its own width. The build queue's order.
/// A 3D cone (the 3D map, 2026-11-07: a tilted view built the ground under the camera, off the screen, before the
/// far half of the screen): cone = [cx, cy, cz, fx, fy, fz, cosmax, gz], the tile's centre at height gz; a tile
/// holding (px, py) (the view's target) always counts as in view.
#[pyfunction]
fn view_distances<'py>(py: Python<'py>, bboxes: PyReadonlyArray2<'py, f64>, px: f64, py_: f64, cone: Vec<f64>,
                       penalty: f64) -> Bound<'py, PyArray1<f64>> {
    let b = bboxes.as_array();
    let n = b.shape()[0];
    let out: Vec<f64> = release(py, n * cone.len().max(1), || {
        (0..n).map(|k| view_distance([b[[k, 0]], b[[k, 1]], b[[k, 2]], b[[k, 3]]], px, py_, &cone, penalty)).collect()
    });
    numpy::ndarray::Array1::from(out).into_pyarray(py)
}

/// One tile's view_distances (the far state machine's build order, host/farstate.rs).
pub fn view_distance(bb: [f64; 4], px: f64, py_: f64, cone: &[f64], penalty: f64) -> f64 {
    let (x0, y0, x1, y1) = (bb[0], bb[1], bb[2], bb[3]);
    let dx = (x0 - px).max(0.0).max(px - x1);
    let dy = (y0 - py_).max(0.0).max(py_ - y1);
    let d = dx.dhypot(dy);
    if cone.len() == 8 {
        if d <= 0.0 {
            return d;
        }
        let (cx, cy, cz) = ((x0 + x1) / 2.0 - cone[0], (y0 + y1) / 2.0 - cone[1], cone[7] - cone[2]);
        let r = (cx * cx + cy * cy + cz * cz).sqrt();
        // (the tile's corner nearest the cone's axis counts too: half its diagonal as an angle at r)
        let slack = ((x1 - x0) * std::f64::consts::FRAC_1_SQRT_2 / r.max(1.0)).min(1.0).dasin();
        let c = ((cx * cone[3] + cy * cone[4] + cz * cone[5]) / r.max(1e-9)).clamp(-1.0, 1.0);
        return if c.dacos() - slack <= cone[6].clamp(-1.0, 1.0).dacos() { d } else { d * penalty };
    }
    if cone.len() != 5 || d <= 0.0 {
        return d;
    }
    let (cx, cy) = ((x0 + x1) / 2.0 - cone[0], (y0 + y1) / 2.0 - cone[1]);
    let r = cx.dhypot(cy);
    if r <= x1 - x0 || (cx * cone[2] + cy * cone[3]) / r >= cone[4] { d } else { d * penalty }
}

/// vegetation._mask_roads' inner loop: the road corridors of segments (n, 4) [ax, ay, bx, by] in CHM grid px (column,
/// row), half widths hw (n) px, in order: mask (rows, cols) |= distance <= hw, and push (3, rows, cols) float32 (dx, dy,
/// distance) where a segment is nearer than any before. float64 as numpy (window, projection, np.hypot), bit for bit.
#[pyfunction]
fn road_corridors<'py>(py: Python<'py>, mut mask: numpy::PyReadwriteArray2<'py, bool>,
                       mut push: Option<numpy::PyReadwriteArray3<'py, f32>>, segs: PyReadonlyArray2<'py, f64>,
                       hw: PyReadonlyArray1<'py, f64>) {
    let s = segs.as_array();
    let h = hw.as_array();
    let mut m = mask.as_array_mut();
    let mut p = push.as_mut().map(|a| a.as_array_mut());
    let (n_r, n_c) = (m.shape()[0] as i64, m.shape()[1] as i64);
    py.detach(|| {
        for k in 0..s.shape()[0] {
            let (a0, a1, b0, b1, hwk) = (s[[k, 0]], s[[k, 1]], s[[k, 2]], s[[k, 3]], h[k]);
            let c0 = ((a0.min(b0) - hwk) as i64).max(0);
            let r0 = ((a1.min(b1) - hwk) as i64).max(0);
            let c1 = ((a0.max(b0) + hwk) as i64 + 2).min(n_c);
            let r1 = ((a1.max(b1) + hwk) as i64 + 2).min(n_r);
            if c1 <= c0 || r1 <= r0 {
                continue;
            }
            let (ab0, ab1) = (b0 - a0, b1 - a1);
            let dot = 0.0 + ab0 * ab0 + ab1 * ab1;
            let l2 = if dot != 0.0 { dot } else { 1e-9 };
            let (nx, ny) = (-ab1, ab0);
            let nl0 = nx.dhypot(ny);
            let nl = if nl0 != 0.0 { nl0 } else { 1.0 };
            for r in r0..r1 {
                let gr = r as f64 + 0.5;
                for c in c0..c1 {
                    let gc = c as f64 + 0.5;
                    let t = (((gc - a0) * ab0 + (gr - a1) * ab1) / l2).clamp(0.0, 1.0);
                    let ox = gc - (a0 + t * ab0);
                    let oy = gr - (a1 + t * ab1);
                    let d = ox.dhypot(oy);
                    let inside = d <= hwk;
                    if inside {
                        m[[r as usize, c as usize]] = true;
                    }
                    if let Some(pa) = p.as_mut() {
                        if inside && d < pa[[2, r as usize, c as usize]] as f64 {
                            let (ux, uy) = if d > 1e-3 { (ox / d.max(1e-3), oy / d.max(1e-3)) } else { (nx / nl, ny / nl) };
                            let go = hwk + 0.6 - d;
                            pa[[0, r as usize, c as usize]] = (ux * go) as f32;
                            pa[[1, r as usize, c as usize]] = (uy * go) as f32;
                            pa[[2, r as usize, c as usize]] = d as f32;
                        }
                    }
                }
            }
        }
    });
}

/// deshadow.horizon_tan's march for a batch of steps: best (n, n) float32 = max(best, (h(step) - h0) / d), h(step) the
/// bilinear sample of hpad (float32) at (pad + iy + fy, pad + ix + fx) as numpy's slices compute it (weights cast to
/// float32 as numpy does with a Python float). steps (k, 5): [iy, ix, fy, fx, d].
#[pyfunction]
fn horizon_steps<'py>(py: Python<'py>, hpad: PyReadonlyArray2<'py, f32>, mut best: numpy::PyReadwriteArray2<'py, f32>,
                      pad: i64, steps: PyReadonlyArray2<'py, f64>) {
    let view = hpad.as_array();
    let w = view.shape()[1];
    let hp = hpad.as_slice().expect("contiguous");
    let st = steps.as_array();
    let n = best.as_array().shape()[0];
    let b = best.as_slice_mut().expect("contiguous");
    let p = pad as usize;
    let steps: Vec<[f64; 5]> = st.outer_iter().map(|r| [r[0], r[1], r[2], r[3], r[4]]).collect();
    py.detach(|| deshadow::core::apply_horizon(hp, w, b, n, p, &steps));
}


/// riverlines._confluences' test: for each point p (m, 2), is any segment a -> b (s, 2) nearer than its hw (s)? float64
/// as numpy's broadcast (squared length sum, clipped projection, np.hypot), bit for bit.
#[pyfunction]
fn points_near_segments<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, a: PyReadonlyArray2<'py, f64>,
                             b: PyReadonlyArray2<'py, f64>, hw: PyReadonlyArray1<'py, f64>) -> Bound<'py, PyArray1<bool>> {
    let (pv, av, bv, hv) = (p.as_array(), a.as_array(), b.as_array(), hw.as_array());
    let out: Vec<bool> = release(py, pv.shape()[0] * av.shape()[0].max(1), || {
        let ns = av.shape()[0];
        let seg: Vec<[f64; 6]> = (0..ns).map(|k| {
            let (a0, a1) = (av[[k, 0]], av[[k, 1]]);
            let (ab0, ab1) = (bv[[k, 0]] - a0, bv[[k, 1]] - a1);
            [a0, a1, ab0, ab1, (ab0 * ab0 + ab1 * ab1).max(1e-9), hv[k]]
        }).collect();
        let np_ = pv.shape()[0];
        let near = |i: usize, g: &[f64; 6]| {
            let (p0, p1) = (pv[[i, 0]], pv[[i, 1]]);
            let t = (((p0 - g[0]) * g[2] + (p1 - g[1]) * g[3]) / g[4]).clamp(0.0, 1.0);
            let d = (p0 - (g[0] + t * g[2])).dhypot(p1 - (g[1] + t * g[3]));
            d < g[5]
        };
        if np_ * ns < 4096 || np_ == 0 {
            return (0..np_).map(|i| seg.iter().any(|g| near(i, g))).collect();
        }
        // a uniform grid over the points: each segment listed in the cells its box (+ its half width) covers, each
        // point tests its own cell's segments (long roads' thousands of segments against a wall's points)
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for i in 0..np_ {
            x0 = x0.min(pv[[i, 0]]); x1 = x1.max(pv[[i, 0]]);
            y0 = y0.min(pv[[i, 1]]); y1 = y1.max(pv[[i, 1]]);
        }
        let cell = (((x1 - x0) * (y1 - y0)).max(1.0) / np_ as f64).sqrt().max(4.0) * 2.0;
        let nx = (((x1 - x0) / cell).floor() as usize + 1).min(4096);
        let ny = (((y1 - y0) / cell).floor() as usize + 1).min(4096);
        let mut grid: Vec<Vec<u32>> = vec![Vec::new(); nx * ny];
        for (k, g) in seg.iter().enumerate() {
            let (ax, ay, bx, by) = (g[0], g[1], g[0] + g[2], g[1] + g[3]);
            let r = g[5];
            let (lx, hx) = (ax.min(bx) - r, ax.max(bx) + r);
            let (ly, hy) = (ay.min(by) - r, ay.max(by) + r);
            if hx < x0 || lx > x1 || hy < y0 || ly > y1 {
                continue;
            }
            let cx0 = (((lx - x0) / cell).floor().max(0.0)) as usize;
            let cx1 = ((((hx - x0) / cell).floor()).max(0.0) as usize).min(nx - 1);
            let cy0 = (((ly - y0) / cell).floor().max(0.0)) as usize;
            let cy1 = ((((hy - y0) / cell).floor()).max(0.0) as usize).min(ny - 1);
            for cy in cy0..=cy1 {
                for cx in cx0..=cx1 {
                    grid[cy * nx + cx].push(k as u32);
                }
            }
        }
        (0..np_).map(|i| {
            let cx = (((pv[[i, 0]] - x0) / cell).floor().max(0.0) as usize).min(nx - 1);
            let cy = (((pv[[i, 1]] - y0) / cell).floor().max(0.0) as usize).min(ny - 1);
            grid[cy * nx + cx].iter().any(|&k| near(i, &seg[k as usize]))
        }).collect()
    });
    numpy::ndarray::Array1::from(out).into_pyarray(py)
}

/// m a square just past a tube's end rises over its floor to be cut (tunnel_holes): a wedge into the opening
const TUNNEL_WEDGE_M: f64 = 1.5;

/// m over a low arch's floor a corner of a terrain square stands at least to be cut away in it (tunnel_holes)
const STANDS_M: f64 = 1.0;

/// roads.tunnel_hole_mask for one tunnel part, into mask (n, n) in place: the samples (ix, iy) of the block (heights u,
/// sample at (x0 + ix * square, y0 + iy * square)) over the tube's footprint (half width hw) beside a segment of xy
/// (k, 2) whose ground lies between its floor z (k,) and the vault th (+- margin); for a low arch (low) instead its
/// mouths (arc within end_m of a portal end flagged m0 / m1) out to hw + side_extra, whatever the height. A tube's
/// test (and with squares a mouth's) is per engine square (the hole flag of a sample cuts the square it is the
/// south-west corner of): any of it within hw, its four corners' ground reaching between the floor and the vault.
/// band (642, a low arch's mouths without squares): the mouth band itself cut too, every square with all four corners
/// on the arch (in the band or over the vault) and one in the band; else only the squares from the band up over the
/// vault (an underwater tunnel's box: its band, level with the floor, was terrain under the floor, two surfaces at
/// one height: Fort McHenry's box mouths, 2026-11-26). A square with a corner off the arch (beside the tube, or past
/// the portal: the road in front, GitHub #450) is never cut by it.
#[pyfunction]
#[pyo3(signature = (mask, u, x0, y0, square, xy, z, hw, th, low, m0, m1, margin, end_m, side_extra, squares, band=false))]
#[allow(clippy::too_many_arguments)]
fn tunnel_holes(py: Python<'_>, mut mask: numpy::PyReadwriteArray2<'_, bool>, u: PyReadonlyArray2<'_, f64>, x0: f64, y0: f64,
                square: f64, xy: PyReadonlyArray2<'_, f64>, z: PyReadonlyArray1<'_, f64>, hw: f64, th: f64, low: bool,
                m0: bool, m1: bool, margin: f64, end_m: f64, side_extra: f64, squares: bool, band: bool) {
    let (uv, xv, zv) = (u.as_array(), xy.as_array(), z.as_array());
    let mut mv = mask.as_array_mut();
    py.detach(|| {
        let n = uv.shape()[0] as i64;
        let k = xv.shape()[0];
        if k < 2 { return; }
        let mut sj = vec![0.0f64; k];
        for j in 1..k { sj[j] = sj[j - 1] + (xv[[j, 0]] - xv[[j - 1, 0]]).dhypot(xv[[j, 1]] - xv[[j - 1, 1]]); }
        let total = sj[k - 1];
        let reach = if low { hw + side_extra } else { hw };
        if low && !squares {
            // a low arch's mouths (end_m: arch_raise's flat band at the floor; the samples further in raised over the
            // vault): the squares with corners in both, the slope from the floor up to the soil across the opening.
            // (Cut by their origin sample, every square within end_m, the squares of a portal facing +x / +y reached
            // a grid step out past its face: a hole in the road in front, cars fell through; GitHub #450, Malaga.)
            let (mut lox, mut loy, mut hix, mut hiy) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
            for j in 0..k {
                lox = lox.min(xv[[j, 0]]); loy = loy.min(xv[[j, 1]]); hix = hix.max(xv[[j, 0]]); hiy = hiy.max(xv[[j, 1]]);
            }
            let g = reach + square;
            let ix0 = (((lox - g - x0) / square).floor() as i64).max(0);
            let iy0 = (((loy - g - y0) / square).floor() as i64).max(0);
            let ix1 = (((hix + g - x0) / square).ceil() as i64).min(n - 2);
            let iy1 = (((hiy + g - y0) / square).ceil() as i64).min(n - 2);
            // a point: 0 off the arch (beside it, or past a portal), 1 in a mouth band, 2 over the vault
            // with its floor there
            let class = |x: f64, y: f64| -> (u8, f64) {
                let (mut bd, mut bs, mut bt, mut bf) = (f64::INFINITY, 0.0, 0.5, 0.0);
                for j in 0..k - 1 {
                    let (ax, ay) = (xv[[j, 0]], xv[[j, 1]]);
                    let (abx, aby) = (xv[[j + 1, 0]] - ax, xv[[j + 1, 1]] - ay);
                    let l2 = (abx * abx + aby * aby).max(1e-12);
                    let t0 = ((x - ax) * abx + (y - ay) * aby) / l2;
                    let t = t0.clamp(0.0, 1.0);
                    let d = (x - (ax + t * abx)).dhypot(y - (ay + t * aby));
                    if d < bd {
                        bd = d;
                        bs = sj[j] + t * (sj[j + 1] - sj[j]);
                        bf = zv[j] + t * (zv[j + 1] - zv[j]);
                        bt = if (j == 0 && t0 < 0.0) || (j == k - 2 && t0 > 1.0) { -1.0 } else { t };
                    }
                }
                // (within the tube's own width: a square past it had no floor under it, a void beside the road)
                if bd > hw || bt < 0.0 { return (0, 0.0); }
                (if (bs <= end_m && m0) || (bs >= total - end_m && m1) { 1 } else { 2 }, bf)
            };
            if ix0 > ix1 || iy0 > iy1 { return; }
            let cols = (ix1 - ix0 + 2) as usize;
            let mut cls = vec![(0u8, 0.0f64); cols * (iy1 - iy0 + 2) as usize];
            for iy in iy0..=iy1 + 1 {
                for ix in ix0..=ix1 + 1 {
                    cls[(iy - iy0) as usize * cols + (ix - ix0) as usize] =
                        class(x0 + ix as f64 * square, y0 + iy as f64 * square);
                }
            }
            for iy in iy0..=iy1 {
                for ix in ix0..=ix1 {
                    let at = |dx: i64, dy: i64| cls[(iy - iy0 + dy) as usize * cols + (ix - ix0 + dx) as usize];
                    let q = [(0, 0), (1, 0), (0, 1), (1, 1)];
                    let c = q.map(|(dx, dy)| at(dx, dy).0);
                    // (tunnelbeside.rs: the ground dips from this tube's roof into another road's lanes, or rises from
                    // its own mouth to another's roof: a square standing up in the tube)
                    let over = q.map(|(dx, dy)| uv[[(iy + dy) as usize, (ix + dx) as usize]] - at(dx, dy).1);
                    let stands = !c.contains(&0) && over.iter().any(|&v| v < th) && over.iter().any(|&v| v > STANDS_M);
                    if stands || (c.contains(&1) && (c.contains(&2) || (band && !c.contains(&0)))) {
                        mv[[iy as usize, ix as usize]] = true;
                    }
                }
            }
            return;
        }
        for j in 0..k - 1 {
            let (ax, ay, bx, by) = (xv[[j, 0]], xv[[j, 1]], xv[[j + 1, 0]], xv[[j + 1, 1]]);
            let (lox, loy, hix, hiy) = (ax.min(bx) - hw, ay.min(by) - hw, ax.max(bx) + hw, ay.max(by) + hw);
            let ix0 = (((lox - x0) / square).floor() as i64 - 2).max(0);     // (squares reaching in from beyond)
            let iy0 = (((loy - y0) / square).floor() as i64 - 2).max(0);
            let ix1 = (((hix - x0) / square).ceil() as i64).min(n - 1);
            let iy1 = (((hiy - y0) / square).ceil() as i64).min(n - 1);
            if ix0 > ix1 || iy0 > iy1 { continue; }
            let (abx, aby) = (bx - ax, by - ay);
            let l2 = (abx * abx + aby * aby).max(1e-12);
            for iy in iy0..=iy1 {
                for ix in ix0..=ix1 {
                    // squares (a tube, a twin tube's mouths): the engine's square (ix, iy) (the hole flag of its
                    // origin sample) at its centre; a low arch's mouth at the sample (arch_raise flattens samples)
                    let c = if squares { 0.5 * square } else { 0.0 };
                    let (xx, yy) = (x0 + ix as f64 * square + c, y0 + iy as f64 * square + c);
                    let t0 = ((xx - ax) * abx + (yy - ay) * aby) / l2;
                    // a tube's squares reach half a diagonal past its ends too, there only those rising into the
                    // opening (a wedge from the road up the cliff beside the mouth; the road in front stays)
                    let ext = if low { 0.0 } else { std::f64::consts::FRAC_1_SQRT_2 * square / l2.sqrt() };
                    let (lo_t, hi_t) = (if j == 0 { -ext } else { 0.0 }, if j == k - 2 { 1.0 + ext } else { 1.0 });
                    if t0 < lo_t || t0 > hi_t { continue; }
                    let beyond = !(0.0..=1.0).contains(&t0);
                    let t = t0.clamp(0.0, 1.0);
                    let d = (xx - (ax + t * abx)).dhypot(yy - (ay + t * aby));
                    let hit = if low {
                        let s = sj[j] + t * (sj[j + 1] - sj[j]);
                        let over = if squares { std::f64::consts::FRAC_1_SQRT_2 * square } else { 0.0 };
                        d <= reach + over && ((s <= end_m && m0) || (s >= total - end_m && m1))
                    } else {
                        // the square's ground (its four corners) reaching between the floor and the vault: a cut
                        // into a cliff (the road at its foot, the next sample over the vault: Malibu Canyon Road's
                        // south portal, GitHub #403) drew one square from the road up the cliff across the opening
                        let floor = zv[j] + t * (zv[j + 1] - zv[j]);
                        let (x1, y1) = ((ix + 1).min(n - 1) as usize, (iy + 1).min(n - 1) as usize);
                        let (xa, ya) = (ix as usize, iy as usize);
                        let g = [uv[[ya, xa]], uv[[ya, x1]], uv[[y1, xa]], uv[[y1, x1]]];
                        let (glo, ghi) = (g.iter().cloned().fold(f64::INFINITY, f64::min),
                                          g.iter().cloned().fold(f64::NEG_INFINITY, f64::max));
                        // (any of the square within hw: its centre within hw + half its diagonal; a square astride
                        // the tube's wall stood a wedge in the opening's side)
                        let rise = if beyond { TUNNEL_WEDGE_M } else { 0.0 };
                        d <= hw + std::f64::consts::FRAC_1_SQRT_2 * square && ghi > floor - margin + rise
                            && glo < floor + th + margin
                    };
                    if hit { mv[[iy as usize, ix as usize]] = true; }
                }
            }
        }
    });
}

/// roads.arch_raise for one low arch, into z (m,) in place at the points (px, py): over the vault (beside a segment of
/// xy within hw) at least floor + th + soil, at its mouths (arc within mouth_m of an end flagged m0 / m1) at most
/// floor - mouth_gap (zero at a handover, otherwise 0.02 m).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (z, px, pyy, xy, zf, hw, th, soil, mouth_m, m0, m1, mouth_gap=0.02))]
fn arch_raise_part(py: Python<'_>, mut z: numpy::PyReadwriteArray1<'_, f64>, px: PyReadonlyArray1<'_, f64>,
                   pyy: PyReadonlyArray1<'_, f64>, xy: PyReadonlyArray2<'_, f64>, zf: PyReadonlyArray1<'_, f64>, hw: f64,
                   th: f64, soil: f64, mouth_m: f64, m0: bool, m1: bool, mouth_gap: f64) {
    let (xv, fv) = (xy.as_array(), zf.as_array());
    let pxs = px.as_slice().expect("contiguous px");
    let pys = pyy.as_slice().expect("contiguous py");
    let zs = z.as_slice_mut().expect("contiguous z");
    release(py, zs.len() * xv.shape()[0].max(1), || {
        let k = xv.shape()[0];
        if k < 2 { return; }
        // per segment: start, direction, squared length, its length, arc at its start, floor at both ends
        let mut seg: Vec<[f64; 8]> = Vec::with_capacity(k - 1);
        let mut s0 = 0.0;
        for j in 0..k - 1 {
            let (ax, ay, abx, aby) = (xv[[j, 0]], xv[[j, 1]], xv[[j + 1, 0]] - xv[[j, 0]], xv[[j + 1, 1]] - xv[[j, 1]]);
            let l2 = (abx * abx + aby * aby).max(1e-12);
            if abx * abx + aby * aby <= 1e-12 { continue; }      // (a point given twice: no way to be past its end)
            let len = abx.dhypot(aby);
            seg.push([ax, ay, abx, aby, l2, s0, fv[j], fv[j + 1]]);
            s0 += len;
        }
        let total = s0;
        if seg.is_empty() { return; }
        let (mut lox, mut loy, mut hix, mut hiy) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for j in 0..k { lox = lox.min(xv[[j, 0]]); loy = loy.min(xv[[j, 1]]); hix = hix.max(xv[[j, 0]]); hiy = hiy.max(xv[[j, 1]]); }
        let (lox, loy, hix, hiy) = (lox - hw, loy - hw, hix + hw, hiy + hw);
        // the box test without branches (random points: a branch here mispredicted half the time, 1.5 ms a block)
        let near: Vec<usize> = pxs.iter().zip(pys.iter()).enumerate()
            .filter(|(_, (&x, &y))| (x >= lox) & (x <= hix) & (y >= loy) & (y <= hiy)).map(|(i, _)| i).collect();
        for i in near {
            let (x, y) = (pxs[i], pys[i]);
            let zi = &mut zs[i];
            // (the nearest point of the whole line, as tunnel_holes' class has it: asked segment by segment, a point on the outer
            // side of a bend, past one segment's end and before the next one's start, was beside none. It stayed at the ground
            // below the roof, and the squares round it were cut away: holes in the lanes of the road over the tunnel)
            let (mut bd, mut at) = (f64::INFINITY, None);
            for (j, g) in seg.iter().enumerate() {
                let t0 = ((x - g[0]) * g[2] + (y - g[1]) * g[3]) / g[4];
                let t = t0.clamp(0.0, 1.0);
                let d = (x - g[0] - t * g[2]).dhypot(y - g[1] - t * g[3]);
                if d < bd {
                    bd = d;
                    at = if (j == 0 && t0 < 0.0) || (j + 1 == seg.len() && t0 > 1.0) { None } else { Some((j, t)) };
                }
            }
            let Some((j, t)) = at else { continue };        // (past a portal)
            if bd > hw { continue; }
            // (floor beside segment j, and whether that lies in a mouth's flat band)
            let beside = |j: usize, t: f64| {
                let g = &seg[j];
                let send = if j + 1 < seg.len() { seg[j + 1][5] } else { total };
                let s = g[5] + t * (send - g[5]);
                (g[6] + t * (g[7] - g[6]), (s <= mouth_m && m0) || (s >= total - mouth_m && m1))
            };
            let (floor, mouth) = beside(j, t);
            if mouth { *zi = zi.min(floor - mouth_gap); continue; }
            // (over the roof of every stretch squarely beside it, where the tunnel turns back near itself higher up)
            *zi = zi.max(floor + th + soil);
            for (j, g) in seg.iter().enumerate() {
                let t = ((x - g[0]) * g[2] + (y - g[1]) * g[3]) / g[4];
                if !(0.0..=1.0).contains(&t) || (x - g[0] - t * g[2]).dhypot(y - g[1] - t * g[3]) > hw { continue; }
                let (floor, mouth) = beside(j, t);
                if !mouth { *zi = zi.max(floor + th + soil); }
            }
        }
    });
}

/// plazas.mesh: triangles (t, 3) over points (n, 2) split at their edges' midpoints (each edge's midpoint shared by
/// both its triangles: no cracks) until every edge is at most max_edge long; returns (points, triangles). The split
/// is by the longest edge first, deterministic.
#[pyfunction]
fn subdivide_tris<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, tris: PyReadonlyArray2<'py, i64>, max_edge: f64)
                       -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>) {
    let (pv, tv) = (pts.as_array(), tris.as_array());
    let (p_out, t_out) = release(py, tv.shape()[0] * 50, || {
        let mut p: Vec<[f64; 2]> = (0..pv.shape()[0]).map(|i| [pv[[i, 0]], pv[[i, 1]]]).collect();
        let mut stack: Vec<[usize; 3]> = (0..tv.shape()[0]).rev()
            .map(|i| [tv[[i, 0]] as usize, tv[[i, 1]] as usize, tv[[i, 2]] as usize]).collect();
        let mut mids: std::collections::HashMap<(usize, usize), usize> = std::collections::HashMap::new();
        let mut out: Vec<[usize; 3]> = Vec::new();
        let max2 = max_edge * max_edge;
        let mut guard = 0usize;
        while let Some(t) = stack.pop() {
            guard += 1;
            if guard > 4_000_000 { out.push(t); continue; }
            let d = |a: usize, b: usize| { let (x, y) = (p[a][0] - p[b][0], p[a][1] - p[b][1]); x * x + y * y };
            let e = [d(t[0], t[1]), d(t[1], t[2]), d(t[2], t[0])];
            let (k, &m) = e.iter().enumerate().fold((0, &e[0]), |acc, (i, v)| if *v > *acc.1 { (i, v) } else { acc });
            if m <= max2 { out.push(t); continue; }
            let (a, b, c) = (t[k], t[(k + 1) % 3], t[(k + 2) % 3]);
            let key = if a < b { (a, b) } else { (b, a) };
            let mi = *mids.entry(key).or_insert_with(|| {
                p.push([(p[a][0] + p[b][0]) / 2.0, (p[a][1] + p[b][1]) / 2.0]);
                p.len() - 1
            });
            stack.push([mi, b, c]);
            stack.push([a, mi, c]);
        }
        (p, out)
    });
    let pa = numpy::ndarray::Array2::from_shape_vec((p_out.len(), 2), p_out.into_iter().flatten().collect()).unwrap();
    let ta = numpy::ndarray::Array2::from_shape_vec((t_out.len(), 3),
        t_out.into_iter().flat_map(|t| t.into_iter().map(|v| v as i64)).collect()).unwrap();
    (pa.into_pyarray(py), ta.into_pyarray(py))
}

/// roadmesh.deck's parapet test: for each deck edge point p (m, 3) of deck owner op (m,), does another deck's surface
/// lie there: a centre-line segment a -> b (s, 3) of another owner (os, (s,)) nearer in plan than its half width hw (s,)
/// with its height there within dz of the point's (a ramp leaving the mainline, the carriageways of one road side by
/// side: no wall between them, 2026-10-17). ends (s,): per segment bit 0 its start, bit 1 its end is the deck's own
/// end, square: nothing at it (within 0.1 m) or past it is under it (a deck going on from another's end at a merge on I-95
/// by the Middle Branch, 2026-10-31: the round end hid both parapets for 7 m).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (p, op, a, b, hw, os, dz, ends=None))]
fn deck_edges_covered<'py>(py: Python<'py>, p: PyReadonlyArray2<'py, f64>, op: PyReadonlyArray1<'py, i64>,
                           a: PyReadonlyArray2<'py, f64>, b: PyReadonlyArray2<'py, f64>, hw: PyReadonlyArray1<'py, f64>,
                           os: PyReadonlyArray1<'py, i64>, dz: f64, ends: Option<PyReadonlyArray1<'py, i64>>)
                           -> Bound<'py, PyArray1<bool>> {
    let (pv, opv, av, bv, hv, osv) = (p.as_array(), op.as_array(), a.as_array(), b.as_array(), hw.as_array(), os.as_array());
    let ev: Vec<i64> = match &ends {
        Some(e) => e.as_array().iter().copied().collect(),
        None => vec![0; av.shape()[0]],
    };
    let out: Vec<bool> = release(py, pv.shape()[0] * av.shape()[0].max(1), || {
        let ns = av.shape()[0];
        // per segment: start, direction, squared length, half width, z at both ends, owner
        let seg: Vec<[f64; 10]> = (0..ns).map(|k| {
            let (a0, a1, a2) = (av[[k, 0]], av[[k, 1]], av[[k, 2]]);
            let (ab0, ab1) = (bv[[k, 0]] - a0, bv[[k, 1]] - a1);
            [a0, a1, ab0, ab1, (ab0 * ab0 + ab1 * ab1).max(1e-9), hv[k], a2, bv[[k, 2]], osv[k] as f64,
             ev.get(k).copied().unwrap_or(0) as f64]
        }).collect();
        const BAND_M: f64 = 0.5;        // m: the band inside hw along a deck's edges (roadmesh.PARAPET_W, 0.45)
        const END_M: f64 = 1.0;
        // per segment its deck's square ends (point, unit direction into the deck), where it has them: the segments
        // from a start (bit 0) to the next end (bit 1) are one deck's
        let mut planes: Vec<(Option<[f64; 4]>, Option<[f64; 4]>)> = vec![(None, None); ns];
        let mut k = 0;
        while k < ns {
            if ev.get(k).copied().unwrap_or(0) & 1 == 0 {
                k += 1;
                continue;
            }
            let mut e = k;
            while e < ns && ev.get(e).copied().unwrap_or(0) & 2 == 0 {
                e += 1;
            }
            if e >= ns {
                break;
            }
            let (gs, ge) = (&seg[k], &seg[e]);
            let (ls, le) = (gs[4].sqrt(), ge[4].sqrt());
            let start = [gs[0], gs[1], gs[2] / ls, gs[3] / ls];
            let end = [ge[0] + ge[2], ge[1] + ge[3], -ge[2] / le, -ge[3] / le];
            for q in planes.iter_mut().take(e + 1).skip(k) {
                *q = (Some(start), Some(end));
            }
            k = e + 1;
        }
        (0..pv.shape()[0]).map(|i| {
            let (p0, p1, p2, o) = (pv[[i, 0]], pv[[i, 1]], pv[[i, 2]], opv[i] as f64);
            seg.iter().zip(planes.iter()).any(|(g, pl)| {
                if g[8] == o { return false; }
                let t = (((p0 - g[0]) * g[2] + (p1 - g[1]) * g[3]) / g[4]).clamp(0.0, 1.0);
                let d = (p0 - (g[0] + t * g[2])).dhypot(p1 - (g[1] + t * g[3]));
                if !(d < g[5] && (p2 - (g[6] + t * (g[7] - g[6]))).abs() < dz) {
                    return false;
                }
                // at or past the deck's square end; within END_M of it only over its slab, not its edge's band (a
                // deck going on at a slight angle from this one's end, their outer edges flush: its corner was in
                // the band, both parapets gone there)
                let edge_band = d > g[5] - BAND_M;
                for q in [pl.0, pl.1].into_iter().flatten() {
                    let into = (p0 - q[0]) * q[2] + (p1 - q[1]) * q[3];
                    if into < 0.1 || (edge_band && into < END_M) {
                        return false;
                    }
                }
                true
            })
        }).collect()
    });
    numpy::ndarray::Array1::from(out).into_pyarray(py)
}

/// Python's repr(round(x, nd)) for a finite float in fixed range (|x| < 1e16, nonzero |x| >= 1e-4): round correctly
/// (ties to even on the exact value, as float.__round__), then the shortest round-trip digits, ".0" for a whole number.
fn py_round_repr(x: f64, nd: usize, out: &mut String) {
    let v: f64 = format!("{:.*}", nd, x).parse().unwrap_or(x);
    let s = format!("{}", v);
    out.push_str(&s);
    if !s.contains('.') && !s.contains('e') && !s.contains("inf") && !s.contains("NaN") {
        out.push_str(".0");
    }
}

/// vegetation.tile_items' rows as json.dumps(rows, separators=(",", ":")) writes them: [[group, round(e, 2), round(n, 2),
/// round(z, 2), round(yaw, 1), round(scale, 3), round(height, 1), round(rank, 4)], ...], byte for byte.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_rows_json<'py>(py: Python<'py>, group: PyReadonlyArray1<'py, i64>, e: PyReadonlyArray1<'py, f64>,
                      n: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>, yaw: PyReadonlyArray1<'py, f64>,
                      scale: PyReadonlyArray1<'py, f64>, height: PyReadonlyArray1<'py, f64>,
                      rank: PyReadonlyArray1<'py, f64>) -> String {
    let (g, e, n, z, yaw, sc, h, r) = (group.as_array(), e.as_array(), n.as_array(), z.as_array(), yaw.as_array(),
                                       scale.as_array(), height.as_array(), rank.as_array());
    py.detach(|| {
        let mut out = String::with_capacity(g.len() * 56 + 2);
        out.push('[');
        for i in 0..g.len() {
            if i > 0 {
                out.push(',');
            }
            out.push('[');
            out.push_str(&g[i].to_string());
            for (x, nd) in [(e[i], 2), (n[i], 2), (z[i], 2), (yaw[i], 1), (sc[i], 3), (h[i], 1), (r[i], 4)] {
                out.push(',');
                py_round_repr(x, nd, &mut out);
            }
            out.push(']');
        }
        out.push(']');
        out
    })
}

fn bc1_565(c: [f64; 3]) -> u16 {
    let r = (c[0].clamp(0.0, 255.0) * 31.0 / 255.0).round() as u16;
    let g = (c[1].clamp(0.0, 255.0) * 63.0 / 255.0).round() as u16;
    let b = (c[2].clamp(0.0, 255.0) * 31.0 / 255.0).round() as u16;
    (r << 11) | (g << 5) | b
}

fn bc1_rgb(x: u16) -> [i32; 3] {
    let r = ((x >> 11) & 31) as i32;
    let g = ((x >> 5) & 63) as i32;
    let b = (x & 31) as i32;
    [(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)]
}

/// One BC1 block (4-colour mode) of 16 RGB texels: endpoints along the block's principal axis (power iteration on
/// the covariance), refined once by least squares on the chosen indices, each texel the nearest of the 4 colours.
fn bc1_block(t: &[[i32; 3]; 16]) -> [u8; 8] {
    let mut mean = [0f64; 3];
    for k in 0..16 {
        for c in 0..3 {
            mean[c] += t[k][c] as f64 / 16.0;
        }
    }
    let mut cov = [[0f64; 3]; 3];
    for k in 0..16 {
        let d = [t[k][0] as f64 - mean[0], t[k][1] as f64 - mean[1], t[k][2] as f64 - mean[2]];
        for i in 0..3 {
            for j in 0..3 {
                cov[i][j] += d[i] * d[j];
            }
        }
    }
    let mut v = [0.577f64, 0.577, 0.577];
    for _ in 0..6 {
        let w = [cov[0][0] * v[0] + cov[0][1] * v[1] + cov[0][2] * v[2],
                 cov[1][0] * v[0] + cov[1][1] * v[1] + cov[1][2] * v[2],
                 cov[2][0] * v[0] + cov[2][1] * v[1] + cov[2][2] * v[2]];
        let n = (w[0] * w[0] + w[1] * w[1] + w[2] * w[2]).sqrt();
        if n < 1e-9 {
            break;
        }
        v = [w[0] / n, w[1] / n, w[2] / n];
    }
    let (mut pmin, mut pmax) = (f64::INFINITY, f64::NEG_INFINITY);
    for k in 0..16 {
        let p = (t[k][0] as f64 - mean[0]) * v[0] + (t[k][1] as f64 - mean[1]) * v[1] + (t[k][2] as f64 - mean[2]) * v[2];
        pmin = pmin.min(p);
        pmax = pmax.max(p);
    }
    let mut e0 = [mean[0] + v[0] * pmax, mean[1] + v[1] * pmax, mean[2] + v[2] * pmax];
    let mut e1 = [mean[0] + v[0] * pmin, mean[1] + v[1] * pmin, mean[2] + v[2] * pmin];
    let mut best: Option<(u64, u16, u16, u32)> = None;
    for pass in 0..2 {
        let (mut c0, mut c1) = (bc1_565(e0), bc1_565(e1));
        if c0 < c1 {
            std::mem::swap(&mut c0, &mut c1);
        }
        let (a, b) = (bc1_rgb(c0), bc1_rgb(c1));
        let pal: [[i32; 3]; 4] = if c0 == c1 {
            [a, a, a, a]
        } else {
            [a, b, [(2 * a[0] + b[0]) / 3, (2 * a[1] + b[1]) / 3, (2 * a[2] + b[2]) / 3],
             [(a[0] + 2 * b[0]) / 3, (a[1] + 2 * b[1]) / 3, (a[2] + 2 * b[2]) / 3]]
        };
        let mut idx = 0u32;
        let mut err = 0u64;
        let mut sel = [0usize; 16];
        for k in 0..16 {
            let mut bi = 0usize;
            let mut be = i32::MAX;
            for (pi, p) in pal.iter().enumerate() {
                let d = (t[k][0] - p[0]).pow(2) + (t[k][1] - p[1]).pow(2) + (t[k][2] - p[2]).pow(2);
                if d < be {
                    be = d;
                    bi = pi;
                }
            }
            sel[k] = bi;
            err += be as u64;
            idx |= (bi as u32) << (2 * k);
        }
        if best.map_or(true, |b| err < b.0) {
            best = Some((err, c0, c1, idx));
        }
        if pass == 1 || c0 == c1 {
            break;
        }
        // least squares on the chosen weights (w of e0: 1, 0, 2/3, 1/3)
        const W: [f64; 4] = [1.0, 0.0, 2.0 / 3.0, 1.0 / 3.0];
        let (mut aa, mut bb, mut ab) = (0f64, 0f64, 0f64);
        let mut ax = [0f64; 3];
        let mut bx = [0f64; 3];
        for k in 0..16 {
            let wa = W[sel[k]];
            let wb = 1.0 - wa;
            aa += wa * wa;
            bb += wb * wb;
            ab += wa * wb;
            for c in 0..3 {
                ax[c] += wa * t[k][c] as f64;
                bx[c] += wb * t[k][c] as f64;
            }
        }
        let det = aa * bb - ab * ab;
        if det.abs() < 1e-9 {
            break;
        }
        for c in 0..3 {
            e0[c] = (bb * ax[c] - ab * bx[c]) / det;
            e1[c] = (aa * bx[c] - ab * ax[c]) / det;
        }
    }
    let (_, c0, c1, idx) = best.unwrap();
    let mut out = [0u8; 8];
    out[0..2].copy_from_slice(&c0.to_le_bytes());
    out[2..4].copy_from_slice(&c1.to_le_bytes());
    out[4..8].copy_from_slice(&idx.to_le_bytes());
    out
}

/// BC1 (DXT1, 4-colour) blocks of an (h, w, 3) uint8 image, row-major, edges padded by repetition.
#[pyfunction]
fn bc1_encode<'py>(py: Python<'py>, img: PyReadonlyArray3<'py, u8>) -> Bound<'py, PyBytes> {
    let a = img.as_array();
    let out = py.detach(|| bc1_encode_core(a));
    PyBytes::new(py, &out)
}

/// bc1_encode's blocks (fartex.rs dds_levels calls it too).
pub(crate) fn bc1_encode_core(a: numpy::ndarray::ArrayView3<u8>) -> Vec<u8> {
    let (h, w) = (a.shape()[0], a.shape()[1]);
    let (nby, nbx) = ((h + 3) / 4, (w + 3) / 4);
    let mut out = vec![0u8; nby * nbx * 8];
    let mut t = [[0i32; 3]; 16];
    for by in 0..nby {
        for bx in 0..nbx {
            for yy in 0..4 {
                let y = (by * 4 + yy).min(h - 1);
                for xx in 0..4 {
                    let x = (bx * 4 + xx).min(w - 1);
                    for c in 0..3 {
                        t[yy * 4 + xx][c] = a[[y, x, c]] as i32;
                    }
                }
            }
            let o = (by * nbx + bx) * 8;
            out[o..o + 8].copy_from_slice(&bc1_block(&t));
        }
    }
    out
}

/// Pillow's Image.transform(MESH, BILINEAR) of an RGBA image (H, W, 4) onto a px x px output, exactly (Pillow warps
/// RGBA premultiplied: RGBA -> RGBa (MULDIV255), the warp, RGBa -> RGBA (255 c / a, clipped)): the mesh is
/// cells x cells boxes of cw px, cell (r, c) the quad nw (qx[r, c], qy[r, c]), sw [r + 1, c], se [r + 1, c + 1],
/// ne [r, c + 1]; Pillow's QUAD coefficients (Image.__transformer), quad_transform at pixel centres and
/// bilinear_filter32RGB (taps clipped to the image, 0 outside it, the value truncated to uint8).
#[pyfunction]
fn mesh_warp<'py>(py: Python<'py>, img: PyReadonlyArray3<'py, u8>, qx: PyReadonlyArray2<'py, f64>,
                  qy: PyReadonlyArray2<'py, f64>, cells: usize, cw: usize, px: usize)
                  -> Bound<'py, numpy::PyArray3<u8>> {
    let (a, qx, qy) = (img.as_array(), qx.as_array(), qy.as_array());
    let out = py.detach(|| fartex::warp_rgba(a, qx, qy, cells, cw, px, 4));
    out.into_pyarray(py)
}

/// Whether the triangle tri (x, y corners) lies within tol of the terrain (grid: terrain_at's) on the plane through
/// the terrain's heights at its corners: checked at the lattice nodes inside and where its sides cross the terrain's
/// edges (follow_tris's test). False where a corner has no terrain.
fn tri_fits(grid: &numpy::ndarray::ArrayView2<f64>, i0: i64, j0: i64, cell: f64, tri: &[[f64; 4]; 3], tol: f64) -> bool {
    let ter = |x: f64, y: f64| terrain_at(grid, i0, j0, cell, x, y);
    let z = [ter(tri[0][0], tri[0][1]), ter(tri[1][0], tri[1][1]), ter(tri[2][0], tri[2][1])];
    let (x0, y0, x1, y1, x2, y2) = (tri[0][0], tri[0][1], tri[1][0], tri[1][1], tri[2][0], tri[2][1]);
    let det = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
    if !z.iter().all(|v| v.is_finite()) || det.abs() < 1e-12 { return false; }
    let plane = |x: f64, y: f64| {
        let s = ((x - x0) * (y2 - y0) - (x2 - x0) * (y - y0)) / det;
        let t = ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) / det;
        (z[0] + s * (z[1] - z[0]) + t * (z[2] - z[0]), s, t)
    };
    let off = |x: f64, y: f64| { let tz = ter(x, y); !tz.is_finite() || (tz - plane(x, y).0).abs() > tol };
    let (lx, hx) = (x0.min(x1).min(x2), x0.max(x1).max(x2));
    let (ly, hy) = (y0.min(y1).min(y2), y0.max(y1).max(y2));
    for gi in ((lx / cell).ceil() as i64)..=((hx / cell).floor() as i64) {
        for gj in ((ly / cell).ceil() as i64)..=((hy / cell).floor() as i64) {
            let (x, y) = (gi as f64 * cell, gj as f64 * cell);
            let (_, s, t) = plane(x, y);
            if s >= -1e-9 && t >= -1e-9 && s + t <= 1.0 + 1e-9 && off(x, y) { return false; }
        }
    }
    for e in 0..3 {
        let (a, b) = (&tri[e], &tri[(e + 1) % 3]);
        for &(nx, ny) in [(1.0, 0.0), (0.0, 1.0), (-1.0, 1.0)].iter() {
            let (da, db) = (nx * a[0] + ny * a[1], nx * b[0] + ny * b[1]);
            let (lo, hi) = (da.min(db), da.max(db));
            for k in ((lo / cell).floor() as i64 + 1)..=((hi / cell).ceil() as i64 - 1) {
                let line = k as f64 * cell;
                if line <= lo || line >= hi { continue; }
                let f = (line - da) / (db - da);
                if off(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f) { return false; }
            }
        }
    }
    true
}

/// follow_tris's input (points x y u v, triangles, source triangle), each triangle that is not within tol of the
/// terrain (tri_fits) halved across its longest side (the first of equals), its halves in turn, at most `depth` levels
/// and while that side is longer than REFINE_MIN_SIDE cells: the new corner is the side's middle ((a + b) / 2: the
/// same bits from either triangle sharing the side). A triangle touching a terrain cell whose corners are more than
/// step_m apart (or one off the grid) is left whole (follow_tris cuts it). Then every triangle with a side another
/// one halved (sides known by their ends' positions to 0.1 mm, as follow_tris's raises) is split at that middle too,
/// and its parts in turn, so no corner hangs on a neighbour's side: both meet in the same corners, and follow_tris
/// gives a corner one height (the ground's there plus its raise) whichever triangle holds it (Codex review: halved
/// next to whole, the edges parted vertically by up to the tolerance). depth 0: the input as it is. Deterministic
/// (one thread, in order: a triangle's parts follow each other in the output; the side map is only looked up).
/// Measured on the v2 overlays (Fells Point, 4 tiles, before the closing splits): a 2-cell floor left 19.7k edge
/// triangles, 1 cell 14.9k, half a cell 14.1k; depth 8-16 the same.
const REFINE_MIN_SIDE: f64 = 0.5;

#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn follow_refine(pv: &numpy::ndarray::ArrayView2<f64>, uvv: &numpy::ndarray::ArrayView2<f64>,
                 tv: &numpy::ndarray::ArrayView2<i64>, grid: &numpy::ndarray::ArrayView2<f64>, i0: i64, j0: i64,
                 cell: f64, tol: f64, step_m: f64, depth: i64) -> (Vec<[f64; 4]>, Vec<[usize; 3]>, Vec<i64>) {
    let mut p: Vec<[f64; 4]> = (0..pv.shape()[0]).map(|i| [pv[[i, 0]], pv[[i, 1]], uvv[[i, 0]], uvv[[i, 1]]]).collect();
    let nt = tv.shape()[0];
    let mut t: Vec<[usize; 3]> = Vec::with_capacity(nt);
    let mut s: Vec<i64> = Vec::with_capacity(nt);
    let cell = if cell > 0.0 { cell } else { 2.0 };
    let stepped = |tri: &[[f64; 4]; 3]| -> bool {
        if !step_m.is_finite() { return false; }
        let (ny, nx) = (grid.shape()[0] as i64, grid.shape()[1] as i64);
        let (lx, hx) = (tri[0][0].min(tri[1][0]).min(tri[2][0]), tri[0][0].max(tri[1][0]).max(tri[2][0]));
        let (ly, hy) = (tri[0][1].min(tri[1][1]).min(tri[2][1]), tri[0][1].max(tri[1][1]).max(tri[2][1]));
        for gi in ((lx / cell).floor() as i64)..=((hx / cell).floor() as i64) {
            for gj in ((ly / cell).floor() as i64)..=((hy / cell).floor() as i64) {
                let (li, lj) = (gi - i0, gj - j0);
                if li < 0 || lj < 0 || li + 1 >= nx || lj + 1 >= ny { return true; }
                let (li, lj) = (li as usize, lj as usize);
                let c = [grid[[lj, li]], grid[[lj, li + 1]], grid[[lj + 1, li]], grid[[lj + 1, li + 1]]];
                let (lo, hi) = c.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |a, &v| (a.0.min(v), a.1.max(v)));
                if !(hi - lo <= step_m) { return true; }
            }
        }
        false
    };
    let len2 = |a: &[f64; 4], b: &[f64; 4]| (a[0] - b[0]) * (a[0] - b[0]) + (a[1] - b[1]) * (a[1] - b[1]);
    let key = |q: &[f64; 4]| ((q[0] * 1e4).round() as i64, (q[1] * 1e4).round() as i64);
    let side = |a: &[f64; 4], b: &[f64; 4]| { let (ka, kb) = (key(a), key(b)); if ka <= kb { (ka, kb) } else { (kb, ka) } };
    let mut halved: std::collections::HashSet<((i64, i64), (i64, i64))> = std::collections::HashSet::new();
    let mut stack: Vec<([usize; 3], i64)> = Vec::new();
    for ti in 0..nt {
        let ix = [tv[[ti, 0]] as usize, tv[[ti, 1]] as usize, tv[[ti, 2]] as usize];
        let corners = [p[ix[0]], p[ix[1]], p[ix[2]]];
        if depth <= 0 || tri_fits(grid, i0, j0, cell, &corners, tol) || stepped(&corners) {
            t.push(ix);
            s.push(ti as i64);
            continue;
        }
        stack.push((ix, 0));
        while let Some((ix, d)) = stack.pop() {
            let c = [p[ix[0]], p[ix[1]], p[ix[2]]];
            let l = [len2(&c[0], &c[1]), len2(&c[1], &c[2]), len2(&c[2], &c[0])];
            let e = if l[0] >= l[1] && l[0] >= l[2] { 0 } else if l[1] >= l[2] { 1 } else { 2 };
            if d >= depth || l[e] <= REFINE_MIN_SIDE * REFINE_MIN_SIDE * cell * cell
                || (d > 0 && tri_fits(grid, i0, j0, cell, &c, tol)) {
                t.push(ix);
                s.push(ti as i64);
                continue;
            }
            let (a, b, o) = (ix[e], ix[(e + 1) % 3], ix[(e + 2) % 3]);
            let (pa, pb) = (p[a], p[b]);
            halved.insert(side(&pa, &pb));
            p.push([(pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5, (pa[2] + pb[2]) * 0.5, (pa[3] + pb[3]) * 0.5]);
            let m = p.len() - 1;
            // (counter-clockwise kept; the first half popped first)
            stack.push(([m, b, o], d + 1));
            stack.push(([a, m, o], d + 1));
        }
    }
    if halved.is_empty() { return (p, t, s); }
    // closing: a side halved anywhere is split in every triangle holding it, at its middle from this triangle's own
    // ends (the same position bits, this triangle's uv); the parts checked again (a middle's own halves)
    let (mut t2, mut s2) = (Vec::with_capacity(t.len()), Vec::with_capacity(t.len()));
    let mut work: Vec<[usize; 3]> = Vec::new();
    for (ix0, &si) in t.iter().zip(s.iter()) {
        work.push(*ix0);
        while let Some(ix) = work.pop() {
            let hit = (0..3).find(|&e| halved.contains(&side(&p[ix[e]], &p[ix[(e + 1) % 3]])));
            match hit {
                None => { t2.push(ix); s2.push(si); }
                Some(e) => {
                    let (a, b, o) = (ix[e], ix[(e + 1) % 3], ix[(e + 2) % 3]);
                    let (pa, pb) = (p[a], p[b]);
                    p.push([(pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5, (pa[2] + pb[2]) * 0.5,
                            (pa[3] + pb[3]) * 0.5]);
                    let m = p.len() - 1;
                    work.push([m, b, o]);
                    work.push([a, m, o]);
                }
            }
        }
    }
    (p, t2, s2)
}

/// The terrain block's height at (x, y) from its samples grid[j, i] (lattice index i0 + i, j0 + j, every cell m): each
/// square cut from its south-west corner to its north-east one, as the engine draws it. NaN outside the grid.
#[inline]
fn terrain_at(grid: &numpy::ndarray::ArrayView2<f64>, i0: i64, j0: i64, cell: f64, x: f64, y: f64) -> f64 {
    let (gx, gy) = (x / cell, y / cell);
    let (mut i, mut j) = (gx.floor() as i64, gy.floor() as i64);
    let (ny, nx) = (grid.shape()[0] as i64, grid.shape()[1] as i64);
    // a point on the grid's last line belongs to the square before it
    if i - i0 == nx - 1 && gx == (i as f64) { i -= 1; }
    if j - j0 == ny - 1 && gy == (j as f64) { j -= 1; }
    let (li, lj) = (i - i0, j - j0);
    if li < 0 || lj < 0 || li + 1 >= nx || lj + 1 >= ny { return f64::NAN; }
    let (fx, fy) = (gx - i as f64, gy - j as f64);
    let (li, lj) = (li as usize, lj as usize);
    let (a, b, c, d) = (grid[[lj, li]], grid[[lj, li + 1]], grid[[lj + 1, li]], grid[[lj + 1, li + 1]]);
    if fy > fx { a + fy * (c - a) + fx * (d - c) } else { a + fx * (b - a) + fy * (d - b) }
}

/// roadmesh.build's road surface on the terrain block: triangles (t, 3) over points (n, 2), uvs (n, 2), each given
/// the terrain's heights at its corners (grid: as terrain_at); where the ground inside departs from that plane by more
/// than tol (checked at the grid points inside and where its edges cross the terrain's edges) it is cut along the
/// terrain's edges and every piece takes the terrain's heights: within tol of the drawn ground
/// everywhere. In a terrain cell whose corners are more than step_m apart (a cutting's wall: the lattice draws it as teeth)
/// no point goes over the cell's lowest corner + max_up (an edge line climbed those teeth in front of the wall as tents
/// of white up to 1.3 m tall, the McGraw-Graben 2026-10-22: it stays at the road's level, the teeth over it).
/// clear (499, the road revamp v2's overlays: roadmesh.SURFACE_V2): when finite, a triangle left whole is raised so
/// that the ground stands at most `clear` over it anywhere inside (an overlay lifted L over the ground dipped under it
/// where the ground bulged more than L between its corners): each input point (known by its position to 0.1 mm: the
/// tile clip copies points per triangle) by the most any of its whole triangles needs (a plane through raised corners
/// is raised everywhere by at least their least), and a cut triangle's pieces by its corners' raises spread
/// barycentrically (on the ground plus that: a whole neighbour's shared edge and theirs meet as they did without clear).
/// The step cap still wins, taken from the terrain cell holding each piece (a whole triangle over a step cell and
/// another cell is cut along the terrain first, its pieces on its own plane): a flat neighbour neither holds a corner on its edge down nor lifts a
/// step cell's piece up the wall. NaN (the default): as before.
/// refine (511, with clear: the road revamp v2's overlays' cost): a triangle the tolerance would cut along the terrain
/// (every lattice line and diagonal through it: ~20 pieces for a 2 x 5 m overlay triangle) is first halved across its
/// longest side, at most `refine` times, until each half is within tol of the ground (follow_refine); the halves'
/// new corners lie on the ground and go through the rest as input points (their raises keyed by position like the
/// others'), and a half still over tol at the last level (or with its longest side under REFINE_MIN_SIDE cells) is
/// cut along the terrain as before. A triangle touching a step cell is left to the cut. A neighbour that did not halve
/// the side they share meets a half's corner within tol (as a whole triangle meets a cut one's pieces); every piece
/// keeps its clearance. 0 (the default): as before.
/// Returns (points (m, 3), uvs (m, 2), triangles (r, 3), source triangle (r,)); points not shared.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (pts, uv, tris, cell, grid, i0, j0, tol, step_m=f64::INFINITY, max_up=f64::INFINITY, clear=f64::NAN,
                    refine=0))]
fn follow_tris<'py>(py: Python<'py>, pts: PyReadonlyArray2<'py, f64>, uv: PyReadonlyArray2<'py, f64>,
                    tris: PyReadonlyArray2<'py, i64>, cell: f64, grid: PyReadonlyArray2<'py, f64>, i0: i64, j0: i64,
                    tol: f64, step_m: f64, max_up: f64, clear: f64, refine: i64)
                    -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray2<i64>>,
                        Bound<'py, PyArray1<i64>>) {
    let (pv, uvv, tv, gv) = (pts.as_array(), uv.as_array(), tris.as_array(), grid.as_array());
    let (p_out, uv_out, t_out, src) = release(py, tv.shape()[0] * 200, || {
        type V = [f64; 4];
        let cell = if cell > 0.0 { cell } else { 2.0 };
        let fams: [(f64, f64); 3] = [(1.0, 0.0), (0.0, 1.0), (-1.0, 1.0)];
        let ter = |x: f64, y: f64| terrain_at(&gv, i0, j0, cell, x, y);
        let mut p_out: Vec<[f64; 3]> = Vec::new();
        let mut uv_out: Vec<[f64; 2]> = Vec::new();
        let mut t_out: Vec<[i64; 3]> = Vec::new();
        let mut src: Vec<i64> = Vec::new();
        let lerp = |a: &V, b: &V, f: f64| -> V {
            [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f]
        };
        // (clear: the whole triangles' output points, input points, need, own heights and caps; the raise per input point)
        // (a point is known by its position to 0.1 mm: the tile clip copies a ribbon's points per triangle)
        let mut whole: Vec<(usize, [usize; 3], [f64; 3], [f64; 3])> = Vec::new();
        let mut cut: Vec<(usize, [usize; 3], [f64; 3], f64, f64)> = Vec::new();
        let mut keys: std::collections::HashMap<(i64, i64), usize> = std::collections::HashMap::new();
        let mut raise: Vec<f64> = Vec::new();
        // the input (refine: with the halves of the triangles the tolerance would cut)
        let (rp, rt, rs) = follow_refine(&pv, &uvv, &tv, &gv, i0, j0, cell, tol, step_m,
                                         if clear.is_finite() { refine.max(0) } else { 0 });
        let mut key_of = |i: usize, raise: &mut Vec<f64>| -> usize {
            let k = ((rp[i][0] * 1e4).round() as i64, (rp[i][1] * 1e4).round() as i64);
            let n = keys.len();
            let id = *keys.entry(k).or_insert(n);
            if id == raise.len() { raise.push(0.0); }
            id
        };
        for ti in 0..rt.len() {
            let tri: Vec<V> = (0..3).map(|k| rp[rt[ti][k]]).collect();
            let z: Vec<f64> = tri.iter().map(|q| ter(q[0], q[1])).collect();
            // the plane through the corners: z = z0 + s (p1 - p0) + t (p2 - p0) in barycentric terms
            let (x0, y0, x1, y1, x2, y2) = (tri[0][0], tri[0][1], tri[1][0], tri[1][1], tri[2][0], tri[2][1]);
            let det = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
            let mut split = !z.iter().all(|v| v.is_finite()) || det.abs() < 1e-12;
            let mut up = 0.0f64;                // (clear: the most the ground stands over the plane inside)
            if !split {
                let plane = |x: f64, y: f64| {
                    let s = ((x - x0) * (y2 - y0) - (x2 - x0) * (y - y0)) / det;
                    let t = ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) / det;
                    (z[0] + s * (z[1] - z[0]) + t * (z[2] - z[0]), s, t)
                };
                let mut dev = |x: f64, y: f64| {
                    let tz = ter(x, y);
                    if !tz.is_finite() { return f64::INFINITY; }
                    let d = tz - plane(x, y).0;
                    if d > up { up = d; }
                    d.abs()
                };
                // the grid points inside
                let (lx, hx) = (x0.min(x1).min(x2), x0.max(x1).max(x2));
                let (ly, hy) = (y0.min(y1).min(y2), y0.max(y1).max(y2));
                'outer: for gi in ((lx / cell).ceil() as i64)..=((hx / cell).floor() as i64) {
                    for gj in ((ly / cell).ceil() as i64)..=((hy / cell).floor() as i64) {
                        let (x, y) = (gi as f64 * cell, gj as f64 * cell);
                        let (_, s, t) = plane(x, y);
                        if s >= -1e-9 && t >= -1e-9 && s + t <= 1.0 + 1e-9 && dev(x, y) > tol { split = true; break 'outer; }
                    }
                }
                // where its edges cross the terrain's edges
                if !split {
                    'edges: for e in 0..3 {
                        let (a, b) = (&tri[e], &tri[(e + 1) % 3]);
                        for &(nx, ny) in fams.iter() {
                            let (da, db) = (nx * a[0] + ny * a[1], nx * b[0] + ny * b[1]);
                            let (lo, hi) = (da.min(db), da.max(db));
                            for k in ((lo / cell).floor() as i64 + 1)..=((hi / cell).ceil() as i64 - 1) {
                                let line = k as f64 * cell;
                                if line <= lo || line >= hi { continue; }
                                let f = (line - da) / (db - da);
                                let q = lerp(a, b, f);
                                if dev(q[0], q[1]) > tol { split = true; break 'edges; }
                            }
                        }
                    }
                }
            }
            // the triangle's own plane (own heights at its corners): the cap over it
            // in a terrain cell holding a step (corners more than step_m apart: a cutting's wall drawn by the lattice as
            // teeth) no point over its lowest corner + max_up
            let cap = |x: f64, y: f64| -> f64 {
                if !step_m.is_finite() { return f64::INFINITY; }
                let (gx, gy) = (x / cell - i0 as f64, y / cell - j0 as f64);
                let (ny, nx) = (gv.shape()[0] as i64, gv.shape()[1] as i64);
                let li = (gx.floor() as i64).clamp(0, nx - 2) as usize;
                let lj = (gy.floor() as i64).clamp(0, ny - 2) as usize;
                let c = [gv[[lj, li]], gv[[lj, li + 1]], gv[[lj + 1, li]], gv[[lj + 1, li + 1]]];
                let (lo, hi) = c.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |a, &v| (a.0.min(v), a.1.max(v)));
                if hi - lo > step_m { lo + max_up } else { f64::INFINITY }
            };
            // (clear: a piece takes the cap of the terrain cell holding it, at every corner: a corner on a flat cell's
            // edge beside a step cell is not held down to the step's lowest corner (under the flat ground), and a flat
            // neighbour does not lift a step cell's piece up the wall. A whole triangle over more than one cell with a
            // step among them is cut along the terrain (each piece then in one cell, on the triangle's own plane); its
            // need still raises its points)
            let mut whole_cap = f64::INFINITY;
            let mut forced = false;
            let mut need_cut = 0.0f64;
            if clear.is_finite() && !split && step_m.is_finite() {
                let (lx, hx) = (x0.min(x1).min(x2), x0.max(x1).max(x2));
                let (ly, hy) = (y0.min(y1).min(y2), y0.max(y1).max(y2));
                let ia = (lx / cell + 1e-9).floor() as i64;
                let ib = ((hx / cell - 1e-9).ceil() as i64 - 1).max(ia);
                let ja = (ly / cell + 1e-9).floor() as i64;
                let jb = ((hy / cell - 1e-9).ceil() as i64 - 1).max(ja);
                let mut stepped = false;
                for gi in ia..=ib {
                    for gj in ja..=jb {
                        let c = cap((gi as f64 + 0.5) * cell, (gj as f64 + 0.5) * cell);
                        if c.is_finite() { stepped = true; whole_cap = c; }
                    }
                }
                if stepped && (ia != ib || ja != jb) {
                    split = true;
                    forced = true;
                    need_cut = (up - clear).max(0.0);
                }
            }
            if !split {
                let base = p_out.len() as i64;
                if clear.is_finite() {
                    let need = (up - clear).max(0.0);
                    let vi = [key_of(rt[ti][0], &mut raise), key_of(rt[ti][1], &mut raise),
                              key_of(rt[ti][2], &mut raise)];
                    for &v in &vi { if need > raise[v] { raise[v] = need; } }
                    whole.push((base as usize, vi, [z[0], z[1], z[2]], [whole_cap; 3]));
                }
                for (k, q) in tri.iter().enumerate() {
                    let cz = if clear.is_finite() { whole_cap } else { cap(q[0], q[1]) };
                    p_out.push([q[0], q[1], z[k].min(cz)]);
                    uv_out.push([q[2], q[3]]);
                }
                t_out.push([base, base + 1, base + 2]);
                src.push(rs[ti]);
                continue;
            }
            let corners = if clear.is_finite() {
                let vi = [key_of(rt[ti][0], &mut raise), key_of(rt[ti][1], &mut raise),
                          key_of(rt[ti][2], &mut raise)];
                for &v in &vi { if need_cut > raise[v] { raise[v] = need_cut; } }
                vi
            } else { [0usize; 3] };
            let mut polys: Vec<Vec<V>> = vec![tri];
            for &(nx, ny) in fams.iter() {
                let mut next: Vec<Vec<V>> = Vec::new();
                for poly in polys.into_iter() {
                    let d: Vec<f64> = poly.iter().map(|q| nx * q[0] + ny * q[1]).collect();
                    let (lo, hi) = d.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |a, &x| (a.0.min(x), a.1.max(x)));
                    let mut rest = poly;
                    for k in ((lo / cell).floor() as i64 + 1)..=((hi / cell).ceil() as i64 - 1) {
                        let line = k as f64 * cell;
                        if line <= lo + 1e-9 || line >= hi - 1e-9 { continue; }
                        let n = rest.len();
                        let mut below: Vec<V> = Vec::new();
                        let mut above: Vec<V> = Vec::new();
                        for j in 0..n {
                            let (a, b) = (&rest[j], &rest[(j + 1) % n]);
                            let (da, db) = (nx * a[0] + ny * a[1] - line, nx * b[0] + ny * b[1] - line);
                            if da <= 0.0 { below.push(*a); }
                            if da >= 0.0 { above.push(*a); }
                            if (da < 0.0 && db > 0.0) || (da > 0.0 && db < 0.0) {
                                let x = lerp(a, b, da / (da - db));
                                below.push(x);
                                above.push(x);
                            }
                        }
                        if below.len() >= 3 { next.push(below); }
                        rest = above;
                        if rest.len() < 3 { break; }
                    }
                    if rest.len() >= 3 { next.push(rest); }
                }
                polys = next;
            }
            for poly in polys.iter() {
                let area: f64 = (0..poly.len()).map(|j| {
                    let (a, b) = (&poly[j], &poly[(j + 1) % poly.len()]);
                    a[0] * b[1] - b[0] * a[1]
                }).sum::<f64>() / 2.0;
                if area.abs() < 1e-8 { continue; }
                let base = p_out.len() as i64;
                // (clear: the cap of the cell holding the piece, its corners' mean inside it)
                let piece_cap = if clear.is_finite() {
                    let k = poly.len() as f64;
                    let (mx, my) = poly.iter().fold((0.0, 0.0), |a, q| (a.0 + q[0], a.1 + q[1]));
                    cap(mx / k, my / k)
                } else { f64::INFINITY };
                for q in poly.iter() {
                    let (mut tz, cz) = (ter(q[0], q[1]), if clear.is_finite() { piece_cap } else { cap(q[0], q[1]) });
                    if clear.is_finite() && det.abs() >= 1e-12 {
                        // (a cut piece takes its whole neighbours' raises too, spread over its triangle
                        // barycentrically: the shared edges stay where they were without clear)
                        let s = ((q[0] - x0) * (y2 - y0) - (x2 - x0) * (q[1] - y0)) / det;
                        let t = ((x1 - x0) * (q[1] - y0) - (q[0] - x0) * (y1 - y0)) / det;
                        // (a triangle cut only for the step cap keeps its own plane, as it would whole: its edges
                        // meet a whole neighbour's exactly; only the cap differs, per piece)
                        if forced { tz = z[0] + s * (z[1] - z[0]) + t * (z[2] - z[0]); }
                        cut.push((p_out.len(), corners, [1.0 - s - t, s, t], tz, cz));
                    }
                    p_out.push([q[0], q[1], tz.min(cz)]);
                    uv_out.push([q[2], q[3]]);
                }
                for a in 1..(poly.len() as i64 - 1) {
                    t_out.push([base, base + a, base + a + 1]);
                    src.push(rs[ti]);
                }
            }
        }
        // (clear: every whole triangle's corners raised by their point's most needed, a cut piece's points by its
        // corners' raises interpolated; the step cap wins)
        for (base, vi, zr, cp) in whole.iter() {
            for k in 0..3 {
                p_out[base + k][2] = (zr[k] + raise[vi[k]]).min(cp[k]);
            }
        }
        for (i, vi, w, tz, cz) in cut.iter() {
            let r = (w[0] * raise[vi[0]] + w[1] * raise[vi[1]] + w[2] * raise[vi[2]]).max(0.0);
            p_out[*i][2] = (tz + r).min(*cz);
        }
        (p_out, uv_out, t_out, src)
    });
    let pa = numpy::ndarray::Array2::from_shape_vec((p_out.len(), 3), p_out.into_iter().flatten().collect()).unwrap();
    let ua = numpy::ndarray::Array2::from_shape_vec((uv_out.len(), 2), uv_out.into_iter().flatten().collect()).unwrap();
    let ta = numpy::ndarray::Array2::from_shape_vec((t_out.len(), 3), t_out.into_iter().flatten().collect()).unwrap();
    (pa.into_pyarray(py), ua.into_pyarray(py), ta.into_pyarray(py), src.into_pyarray(py))
}

/// grading._add_cuts, its probes: per vertex of a road's centreline xy (n, 2), points on its left, then its right, at
/// the offsets o from the carriageway's edge (road_half) out past the core (half): road_half + every step m short of
/// the core's edge, then half + 0, step, .. reach. Returns (points (2 * n * m, 2) in side, vertex, offset order, o (m,)).
#[pyfunction]
fn sharp_probes<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, road_half: f64, half: f64, reach: f64, step: f64)
                     -> (Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>) {
    let p = xy.as_array();
    let n = p.nrows();
    let count = ((reach + 1e-9) / step).ceil().max(0.0) as usize;       // numpy.arange(0, reach + 1e-9, step)
    let offs: Vec<f64> = (0..count).map(|i| i as f64 * step).collect();
    let mut o: Vec<f64> = offs.iter().filter(|&&v| v < half - road_half).map(|&v| road_half + v).collect();
    o.extend(offs.iter().map(|&v| (road_half + v) + (half - road_half)));
    let m = o.len();
    let mut out = Vec::with_capacity(2 * n * m * 2);
    // the unit tangents (numpy.gradient: central differences inside, one-sided at the ends) and left normals
    let mut nl = Vec::with_capacity(n);
    for i in 0..n {
        let (a, b, d) = if n < 2 { (0, 0, 1.0) } else if i == 0 { (1, 0, 1.0) } else if i == n - 1 { (n - 1, n - 2, 1.0) }
                        else { (i + 1, i - 1, 2.0) };
        let (tx, ty) = ((p[[a, 0]] - p[[b, 0]]) / d, (p[[a, 1]] - p[[b, 1]]) / d);
        let l = tx.dhypot(ty).max(1e-9);
        nl.push((-(ty / l), tx / l));
    }
    for side in [1.0f64, -1.0] {
        for i in 0..n {
            let (nx, ny) = (nl[i].0 * side, nl[i].1 * side);
            for &ov in &o {
                out.push(p[[i, 0]] + nx * ov);
                out.push(p[[i, 1]] + ny * ov);
            }
        }
    }
    let a = numpy::ndarray::Array2::from_shape_vec((2 * n * m, 2), out).unwrap();
    (a.into_pyarray(py), o.into_pyarray(py))
}

/// grading._add_cuts, the walls: from the raw ground g at sharp_probes' points (2 * n * m,) and the road's heights z
/// (n,) at its vertices, per segment and side (left, then right) a cutting's (wall offset, top height, top offset), NaN
/// where none (a drop: its wall only), as Plan.cut (n - 1, 6); None when there is no cutting at all. A climb counts
/// where the ground rises min_m or more at grade or steeper on average (from a quarter to 90 % of it), over runs of
/// run_n vertices at least; its wall is where the climb is half done (never nearer than road_half + 0.2), its top
/// where it is 90 % done. The same reading of a fall: the road's core ends there, nothing raised, and never before its
/// full half width (its sidewalk on the level: it hung down the drop, Munich's McGraw-Graben).
#[pyfunction]
fn sharp_cuts<'py>(py: Python<'py>, g: PyReadonlyArray1<'py, f64>, z: PyReadonlyArray1<'py, f64>,
                   o: PyReadonlyArray1<'py, f64>, road_half: f64, half: f64, min_m: f64, grade: f64, step: f64,
                   run_n: usize)
                   -> Option<Bound<'py, PyArray2<f64>>> {
    let (g, z, o) = (g.as_array(), z.as_array(), o.as_array());
    let n = z.len();
    let m = o.len();
    if n < 2 || m == 0 || g.len() != 2 * n * m {
        return None;
    }
    let first = |r: &[f64], v: f64| r.iter().position(|&x| x >= v).unwrap_or(0);    // numpy.argmax of r >= v
    // (ok, wall offset, top rise, top offset) of a climb r (m,); its wall no nearer than near
    let wall_of = |r: &[f64], near: f64| -> (bool, f64, f64, f64) {
        let top = r.iter().fold(f64::NEG_INFINITY, |a, &b| if a.is_nan() || b.is_nan() { f64::NAN } else { a.max(b) });
        let ti = first(r, 0.9 * top);
        let half_i = first(r, top / 2.0);
        let foot_i = first(r, 0.25 * top);
        let steep = (top * 0.75) / (o[ti] - o[foot_i]).max(step);
        (top >= min_m && steep >= grade, o[half_i].max(near), top, o[ti])
    };
    let nan = f64::NAN;
    let mut cols: Vec<Vec<f64>> = Vec::with_capacity(6);
    for side in 0..2 {
        let (mut ok, mut wall, mut ztop, mut reach) = (vec![false; n], vec![0.0; n], vec![nan; n], vec![0.0; n]);
        let mut rise = vec![0.0f64; m];
        let mut fall = vec![0.0f64; m];
        for i in 0..n {
            let base = (side * n + i) * m;
            for k in 0..m {
                rise[k] = g[base + k] - z[i];
                fall[k] = -rise[k];
            }
            let (ok_up, wall_up, top, reach_o) = wall_of(&rise, road_half + 0.2);
            let (ok_dn, wall_dn, _, _) = wall_of(&fall, half);
            ok[i] = ok_up || ok_dn;
            wall[i] = if ok_up { wall_up } else { wall_dn };
            if ok_up {
                ztop[i] = z[i] + top;
            }
            reach[i] = reach_o;
        }
        // runs of run_n vertices at least (a single steep sample is noise, not a wall)
        let mut run = vec![false; n];
        let mut i = 0;
        while i < n {
            if !ok[i] {
                i += 1;
                continue;
            }
            let mut e = i;
            while e + 1 < n && ok[e + 1] {
                e += 1;
            }
            if e + 1 - i >= run_n {
                for q in i..=e {
                    run[q] = true;
                }
            }
            i = e + 1;
        }
        let (mut cw, mut ct, mut cr) = (vec![nan; n - 1], vec![nan; n - 1], vec![nan; n - 1]);
        for s in 0..n - 1 {
            if !(run[s] && run[s + 1]) {
                continue;
            }
            cw[s] = wall[s].max(wall[s + 1]);
            if ztop[s].is_finite() && ztop[s + 1].is_finite() {
                ct[s] = ztop[s].min(ztop[s + 1]);
                cr[s] = reach[s].max(reach[s + 1]);
            }
        }
        cols.push(cw);
        cols.push(ct);
        cols.push(cr);
    }
    if !cols[0].iter().chain(cols[3].iter()).any(|v| v.is_finite()) {
        return None;
    }
    let mut flat = Vec::with_capacity((n - 1) * 6);
    for s in 0..n - 1 {
        for c in &cols {
            flat.push(c[s]);
        }
    }
    Some(numpy::ndarray::Array2::from_shape_vec((n - 1, 6), flat).unwrap().into_pyarray(py))
}


/// The points of a polyline xy (k, 2) at a tight bend: its direction half_span m back along it and half_span m on differ by
/// min_turn_deg or more (a hairpin's apex and its approaches). Retaining walls and sharp cuttings stop there (the user,
/// the Stelvio Pass 2026-10-21: the wall between a hairpin's legs ran on into the turn, full height to its end).
#[pyfunction]
fn tight_bends<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, half_span: f64, min_turn_deg: f64)
                    -> Bound<'py, PyArray1<bool>> {
    tight_bends_core(xy.as_array(), half_span, min_turn_deg).into_pyarray(py)
}

/// tight_bends on a view (roads' spec kernels call it in Rust).
pub(crate) fn tight_bends_core(p: numpy::ndarray::ArrayView2<f64>, half_span: f64, min_turn_deg: f64) -> Vec<bool> {
    let k = p.nrows();
    let mut out = vec![false; k];
    if k < 3 {
        return out;
    }
    let mut s = vec![0.0f64; k];
    for i in 1..k {
        s[i] = s[i - 1] + (p[[i, 0]] - p[[i - 1, 0]]).dhypot(p[[i, 1]] - p[[i - 1, 1]]);
    }
    let dir = |d: f64| -> (f64, f64) {         // the unit direction of the segment at arc d (clamped)
        let d = d.clamp(0.0, s[k - 1]);
        let mut j = s.partition_point(|&v| v < d).clamp(1, k - 1);
        while j > 1 && s[j] - s[j - 1] < 1e-9 {
            j -= 1;
        }
        let (dx, dy) = (p[[j, 0]] - p[[j - 1, 0]], p[[j, 1]] - p[[j - 1, 1]]);
        let l = dx.dhypot(dy).max(1e-12);
        (dx / l, dy / l)
    };
    let cos_min = min_turn_deg.to_radians().dcos();
    for i in 0..k {
        let (ux, uy) = dir(s[i] - half_span);
        let (vx, vy) = dir(s[i] + half_span);
        out[i] = ux * vx + uy * vy <= cos_min;
    }
    out
}


/// grading.hairpin_cores: for each of the points rows (indices into a polyline xy (k, 2)), its distance to the nearest
/// stretch of the same line that is folded back by it: nearer than ratio x the distance along the line between them (a
/// hairpin's other leg across its narrow middle, not the turn round it nor its own leg); infinity where none is.
#[pyfunction]
fn fold_clearance<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, rows: numpy::PyReadonlyArray1<'py, i64>,
                       ratio: f64) -> Bound<'py, PyArray1<f64>> {
    let (p, rows) = (xy.as_array(), rows.as_array());
    let k = p.nrows();
    let mut s = vec![0.0f64; k];
    for i in 1..k {
        s[i] = s[i - 1] + (p[[i, 0]] - p[[i - 1, 0]]).dhypot(p[[i, 1]] - p[[i - 1, 1]]);
    }
    let out: Vec<f64> = rows.iter().map(|&r| {
        let i = r.clamp(0, k as i64 - 1) as usize;
        let (x, y) = (p[[i, 0]], p[[i, 1]]);
        let mut best = f64::INFINITY;
        for j in 0..k.saturating_sub(1) {
            let (ax, ay, bx, by) = (p[[j, 0]], p[[j, 1]], p[[j + 1, 0]], p[[j + 1, 1]]);
            let (dx, dy) = (bx - ax, by - ay);
            let l2 = dx * dx + dy * dy;
            let t = if l2 > 1e-12 { (((x - ax) * dx + (y - ay) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
            let d = (x - ax - t * dx).dhypot(y - ay - t * dy);
            if d < best && d < ratio * (s[j] + t * (s[j + 1] - s[j]) - s[i]).abs() {
                best = d;
            }
        }
        best
    }).collect();
    out.into_pyarray(py)
}

/// vegetation.regional: the groups of a region from the generic ones (group, height m, lat, lon, ESA WorldCover class,
/// a hashed [0, 1) per item) by a coarse climate. ids: the group ids (deciduous, conifer, shrub, rock, pine_west, palm,
/// juniper, desert_shrub, desert_rock, oak_west, tropical); wc: WorldCover's (shrub, bare, grass, built) classes.
/// Palms are most town trees only where they are in life: South Florida, the Rio Grande Valley, coastal Southern
/// California, the tropics; a few along the rest of the Gulf Coast (GitHub #110: Houston and Austin were mostly palms,
/// in life live oaks and loblolly pines). The Southeast's conifers are pines. med (per item) / g_med: the Mediterranean
/// basin's Cs climates (zone ZONE_MED, vegetation.mediterranean): most broadleaves and conifers there are its own (holm
/// and cork oaks, olives, maritime pines, cypresses: Italy's stock trees), MED_SHARE of them (more in town).
/// zone (per item, vegetation.regional): ZONE_MED; ZONE_RIPARIAN, temperate Europe's river banks: RIPARIAN_SHARE of the
/// broadleaves are poplars (black and hybrid poplars of the Loire, the Po, the Danube; ext[2]); ZONE_HOT_DESERT, North
/// America's hot deserts (Koppen BWh: the Mojave, Sonoran, Chihuahuan): CREOSOTE_SHARE of the desert shrubs are
/// creosote bushes (ext[3]). Australia (its box): AUS_SHARE of the trees are eucalypts (ext[1]; in town fewer).
/// ext: (g_med, g_euc, g_poplar, g_creosote), 255 none.
#[pyfunction]
#[pyo3(signature = (group, height, lat, lon, lcls, u, ids, wc, zone=None, ext=[255, 255, 255, 255]))]
#[allow(clippy::too_many_arguments)]
fn regional_groups<'py>(py: Python<'py>, group: PyReadonlyArray1<'py, u8>, height: PyReadonlyArray1<'py, f64>,
                        lat: PyReadonlyArray1<'py, f64>, lon: PyReadonlyArray1<'py, f64>,
                        lcls: PyReadonlyArray1<'py, u8>, u: PyReadonlyArray1<'py, f64>, ids: [u8; 11], wc: [u8; 4],
                        zone: Option<PyReadonlyArray1<'py, u8>>, ext: [u8; 4])
                        -> Bound<'py, PyArray1<u8>> {
    const MED_SHARE: (f64, f64) = (0.75, 0.9);      // (open country, in town)
    const AUS_SHARE: (f64, f64) = (0.85, 0.6);
    const RIPARIAN_SHARE: f64 = 0.4;
    const CREOSOTE_SHARE: f64 = 0.7;
    const ZONE_MED: u8 = 1;
    const ZONE_RIPARIAN: u8 = 2;
    const ZONE_HOT_DESERT: u8 = 3;
    let [g_med, g_euc, g_poplar, g_creosote] = ext;
    let zone = zone.map(|m| m.as_array().to_vec());
    let (group, height, lat, lon, lcls, u) = (group.as_array(), height.as_array(), lat.as_array(), lon.as_array(),
                                               lcls.as_array(), u.as_array());
    let [g_dec, g_con, g_shrub, g_rock, g_pine_w, g_palm, g_juniper, g_dshrub, g_drock, g_oak_w, g_trop] = ids;
    let [wc_shrub, wc_bare, wc_grass, wc_built] = wc;
    let n = group.len();
    let mut out = vec![0u8; n];
    for i in 0..n {
        let (mut g, h, la, lo, c, ui) = (group[i], height[i], lat[i], lon[i], lcls[i], u[i]);
        let west_coast = lo < -114.0 && la > 32.0 && la < 49.5;
        let dry_west = lo < -102.0 && la > 25.0 && la < 46.0 && !(lo < -121.0 && la > 37.0);
        let open_dry = dry_west && (c == wc_shrub || c == wc_bare || c == wc_grass);
        let tropics = la.abs() < 23.5;
        let built = c == wc_built;
        let north_america = la > 24.0 && lo > -170.0 && lo < -50.0;
        // where palms are most town trees: South Florida, the Rio Grande Valley, coastal Southern California
        let palm_land = (la < 29.0 && lo > -82.8 && lo < -79.5) || (la < 26.9 && lo > -99.8 && lo < -96.8)
            || (la < 34.6 && lo < -114.0 && la > 20.0);
        let gulf = !palm_land && la < 30.8 && lo > -98.0 && lo < -80.0;
        let southeast = la < 35.5 && lo > -98.5 && lo < -75.0;
        // towns of the dry West are irrigated broadleaves far more than conifers (Moab's photos)
        if dry_west && built && g == g_con && ui < 0.8 {
            g = g_dec;
        }
        let tree = g == g_dec || g == g_con;
        if (west_coast || southeast) && g == g_con {       // the west's pines; the Southeast's loblolly / slash pines
            g = g_pine_w;
        }
        if west_coast && g == g_dec && h < 11.0 {
            g = g_oak_w;
        }
        if open_dry && tree && h < 9.0 {                    // dry open country: junipers
            g = g_juniper;
        }
        if open_dry && g == g_con {
            g = g_pine_w;
        }
        let arid = !north_america && (c == wc_shrub || c == wc_bare) && la.abs() < 42.0;
        if (dry_west || arid) && g == g_shrub {
            g = g_dshrub;
        }
        if (dry_west || arid) && g == g_rock {
            g = g_drock;
        }
        let palm_p = if palm_land || tropics { if built { 0.6 } else { 0.2 } }
                     else if gulf { if built { 0.08 } else { 0.02 } } else { 0.0 };
        if tree && ui < palm_p {
            g = g_palm;
        }
        let australia = la > -44.0 && la < -10.0 && lo > 112.0 && lo < 154.0;
        if australia && g_euc != 255 && (g == g_dec || g == g_con)
            && ui < if built { AUS_SHARE.1 } else { AUS_SHARE.0 } {
            g = g_euc;
        }
        if tropics && g == g_dec && h >= 12.0 {
            g = g_trop;
        }
        let z = zone.as_ref().and_then(|m| m.get(i).copied()).unwrap_or(0);
        if z == ZONE_MED && g_med != 255 && (g == g_dec || g == g_con)
            && ui < if built { MED_SHARE.1 } else { MED_SHARE.0 } {
            g = g_med;
        }
        if z == ZONE_RIPARIAN && g_poplar != 255 && g == g_dec && ui < RIPARIAN_SHARE {
            g = g_poplar;
        }
        if z == ZONE_HOT_DESERT && g_creosote != 255 && g == g_dshrub && ui < CREOSOTE_SHARE {
            g = g_creosote;
        }
        out[i] = g;
    }
    out.into_pyarray(py)
}


/// Each segment of a polyline xy (k, 2) clipped to the box (x0, y0, x1, y1) (Liang-Barsky): (k - 1, 2) the parameters
/// (t0, t1) along it of the part inside, NaN for a segment wholly outside. grading: a long road's plan trimmed to its
/// cell's own box, so every stretch of road is planned once (GitHub #108 / the Stelvio Pass: overlapping copies from
/// neighbouring cells counted a road several times, the ground graded differently by every batch).
#[pyfunction]
fn clip_segments<'py>(py: Python<'py>, xy: PyReadonlyArray2<'py, f64>, bx: (f64, f64, f64, f64))
                      -> Bound<'py, PyArray2<f64>> {
    let p = xy.as_array();
    let k = p.nrows();
    let n = k.saturating_sub(1);
    let (x0, y0, x1, y1) = bx;
    let mut out = vec![f64::NAN; n * 2];
    for i in 0..n {
        let (ax, ay, bx_, by) = (p[[i, 0]], p[[i, 1]], p[[i + 1, 0]], p[[i + 1, 1]]);
        let (dx, dy) = (bx_ - ax, by - ay);
        let (mut t0, mut t1) = (0.0f64, 1.0f64);
        let mut inside = true;
        for (pp, qq) in [(-dx, ax - x0), (dx, x1 - ax), (-dy, ay - y0), (dy, y1 - ay)] {
            if pp.abs() < 1e-15 {
                if qq < 0.0 {
                    inside = false;
                    break;
                }
            } else {
                let r = qq / pp;
                if pp < 0.0 {
                    if r > t1 { inside = false; break; }
                    if r > t0 { t0 = r; }
                } else {
                    if r < t0 { inside = false; break; }
                    if r < t1 { t1 = r; }
                }
            }
        }
        if inside && t1 > t0 {
            out[2 * i] = t0;
            out[2 * i + 1] = t1;
        }
    }
    numpy::ndarray::Array2::from_shape_vec((n, 2), out).unwrap().into_pyarray(py)
}


/// roads.TunnelProfiles._road_caps' search: the first of the probe points (m, 2) (in order) that lies within
/// radius[l] + gap of a road line l (vertices pts[starts[l]..starts[l + 1]]), lines tested in order, each by its nearest
/// segment; lines of fewer than 2 points or with an end within join_m of p are left out. (probe index, the nearest
/// point on that line) or None. The same float64 sums as the numpy loop it replaced (2 s of a Munich block).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn first_probe_near_lines(pts: PyReadonlyArray2<f64>, starts: PyReadonlyArray1<i64>, radius: PyReadonlyArray1<f64>,
                          gap: f64, p: (f64, f64), join_m: f64, probes: PyReadonlyArray2<f64>)
                          -> Option<(usize, f64, f64)> {
    let (pv, st, rv, qv) = (pts.as_array(), starts.as_array(), radius.as_array(), probes.as_array());
    let nl = rv.len();
    let m = qv.nrows();
    if m == 0 {
        return None;
    }
    let (mut qx0, mut qy0, mut qx1, mut qy1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for i in 0..m {
        qx0 = qx0.min(qv[[i, 0]]); qx1 = qx1.max(qv[[i, 0]]);
        qy0 = qy0.min(qv[[i, 1]]); qy1 = qy1.max(qv[[i, 1]]);
    }
    // the lines that count: not joined at p, their box near the probes
    let mut lines: Vec<usize> = Vec::new();
    for l in 0..nl {
        let (a, b) = (st[l] as usize, st[l + 1] as usize);
        if b < a + 2 {
            continue;
        }
        let d0 = (pv[[a, 0]] - p.0).dhypot(pv[[a, 1]] - p.1);
        let d1 = (pv[[b - 1, 0]] - p.0).dhypot(pv[[b - 1, 1]] - p.1);
        if d0.min(d1) < join_m {
            continue;
        }
        let r = rv[l] + gap;
        let (mut lx, mut ly, mut hx, mut hy) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for k in a..b {
            lx = lx.min(pv[[k, 0]]); hx = hx.max(pv[[k, 0]]);
            ly = ly.min(pv[[k, 1]]); hy = hy.max(pv[[k, 1]]);
        }
        if hx + r < qx0 || lx - r > qx1 || hy + r < qy0 || ly - r > qy1 {
            continue;
        }
        lines.push(l);
    }
    for i in 0..m {
        let (qx, qy) = (qv[[i, 0]], qv[[i, 1]]);
        for &l in &lines {
            let (a, b) = (st[l] as usize, st[l + 1] as usize);
            let (mut best, mut bx, mut by) = (f64::INFINITY, 0.0, 0.0);
            for k in a..b - 1 {
                let (ax, ay) = (pv[[k, 0]], pv[[k, 1]]);
                let (dx, dy) = (pv[[k + 1, 0]] - ax, pv[[k + 1, 1]] - ay);
                let t = (((qx - ax) * dx + (qy - ay) * dy) / (dx * dx + dy * dy).max(1e-9)).clamp(0.0, 1.0);
                let (cx, cy) = (ax + t * dx, ay + t * dy);
                let d = (cx - qx).dhypot(cy - qy);
                if d < best {
                    best = d;
                    bx = cx;
                    by = cy;
                }
            }
            if best < rv[l] + gap {
                return Some((i, bx, by));
            }
        }
    }
    None
}

/// terrainpatch.mesh: a height grid z (ny, nx) over xs (nx,) and ys (ny,) as a mesh relative to (ox, oy, 0):
/// positions (nx*ny, 3) float32 row-major (y rows, x columns), triangles (2*(nx-1)*(ny-1), 3) int32, two a quad
/// (a b d, a d c: counter-clockwise from above), the first of every quad, then the second.
#[pyfunction]
fn grid_mesh<'py>(py: Python<'py>, xs: PyReadonlyArray1<'py, f64>, ys: PyReadonlyArray1<'py, f64>,
                  z: PyReadonlyArray2<'py, f64>, ox: f64, oy: f64)
                  -> PyResult<(Bound<'py, PyArray2<f32>>, Bound<'py, PyArray2<i32>>)> {
    let (xv, yv, zv) = (xs.as_array(), ys.as_array(), z.as_array());
    let (nx, ny) = (xv.len(), yv.len());
    if zv.shape() != [ny, nx] {
        return Err(pyo3::exceptions::PyValueError::new_err("grid_mesh: z must be (len(ys), len(xs))"));
    }
    let mut pos = numpy::ndarray::Array2::<f32>::zeros((nx * ny, 3));
    for j in 0..ny {
        for i in 0..nx {
            let k = j * nx + i;
            pos[[k, 0]] = (xv[i] - ox) as f32;
            pos[[k, 1]] = (yv[j] - oy) as f32;
            pos[[k, 2]] = zv[[j, i]] as f32;
        }
    }
    let q = nx.saturating_sub(1) * ny.saturating_sub(1);
    let mut tris = numpy::ndarray::Array2::<i32>::zeros((2 * q, 3));
    let mut t = 0;
    for half in 0..2 {
        for j in 0..ny.saturating_sub(1) {
            for i in 0..nx.saturating_sub(1) {
                let a = (j * nx + i) as i32;
                let (b, c, d) = (a + 1, a + nx as i32, a + nx as i32 + 1);
                let row = if half == 0 { [a, b, d] } else { [a, d, c] };
                for m in 0..3 { tris[[t, m]] = row[m]; }
                t += 1;
            }
        }
    }
    Ok((pos.into_pyarray(py), tris.into_pyarray(py)))
}

/// Which points lie on any of the triangles (2D): tris (n, 6) as x0 y0 x1 y1 x2 y2, pts (m, 2) -> bool (m,).
/// The triangles are bucketed by their boxes in square cells of `cell` m; a point on an edge counts as on it.
/// (plazas.py: a paved area's ground the road mesh already covers is left out.)
#[pyfunction]
fn points_on_tris<'py>(py: Python<'py>, tris: PyReadonlyArray2<'py, f64>, pts: PyReadonlyArray2<'py, f64>, cell: f64)
                       -> PyResult<Bound<'py, PyArray1<bool>>> {
    let t = tris.as_array();
    let p = pts.as_array();
    if t.ncols() != 6 || p.ncols() != 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("points_on_tris: tris (n, 6), pts (m, 2)"));
    }
    let (n, m) = (t.nrows(), p.nrows());
    let mut out = vec![false; m];
    if n == 0 || m == 0 || !(cell > 0.0) {
        return Ok(out.into_pyarray(py));
    }
    let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for i in 0..n {
        for k in 0..3 {
            x0 = x0.min(t[[i, 2 * k]]); x1 = x1.max(t[[i, 2 * k]]);
            y0 = y0.min(t[[i, 2 * k + 1]]); y1 = y1.max(t[[i, 2 * k + 1]]);
        }
    }
    let nx = (((x1 - x0) / cell).floor() as usize + 1).min(4096);
    let ny = (((y1 - y0) / cell).floor() as usize + 1).min(4096);
    let ix = |x: f64| (((x - x0) / cell).floor().max(0.0) as usize).min(nx - 1);
    let iy = |y: f64| (((y - y0) / cell).floor().max(0.0) as usize).min(ny - 1);
    let mut cells: Vec<Vec<u32>> = vec![Vec::new(); nx * ny];
    for i in 0..n {
        let xs = [t[[i, 0]], t[[i, 2]], t[[i, 4]]];
        let ys = [t[[i, 1]], t[[i, 3]], t[[i, 5]]];
        let (a, b) = (ix(xs[0].min(xs[1]).min(xs[2])), ix(xs[0].max(xs[1]).max(xs[2])));
        let (c, d) = (iy(ys[0].min(ys[1]).min(ys[2])), iy(ys[0].max(ys[1]).max(ys[2])));
        for j in c..=d {
            for k in a..=b {
                cells[j * nx + k].push(i as u32);
            }
        }
    }
    for q in 0..m {
        let (x, y) = (p[[q, 0]], p[[q, 1]]);
        if x < x0 || x > x1 || y < y0 || y > y1 {
            continue;
        }
        for &i in &cells[iy(y) * nx + ix(x)] {
            let i = i as usize;
            let (ax, ay, bx, by, cx, cy) = (t[[i, 0]], t[[i, 1]], t[[i, 2]], t[[i, 3]], t[[i, 4]], t[[i, 5]]);
            let d1 = (bx - ax) * (y - ay) - (by - ay) * (x - ax);
            let d2 = (cx - bx) * (y - by) - (cy - by) * (x - bx);
            let d3 = (ax - cx) * (y - cy) - (ay - cy) * (x - cx);
            let neg = d1 < 0.0 || d2 < 0.0 || d3 < 0.0;
            let pos = d1 > 0.0 || d2 > 0.0 || d3 > 0.0;
            if !(neg && pos) {
                out[q] = true;
                break;
            }
        }
    }
    Ok(out.into_pyarray(py))
}

/// The longest run (m) of wet points along the line xy (n, 2) that touches neither end, measured between the dry
/// points either side of it (roads.wet_run_inside: a tunnel under a river, not a portal on its bank).
#[pyfunction]
fn wet_run_inside(xy: PyReadonlyArray2<f64>, wet: PyReadonlyArray1<bool>) -> PyResult<f64> {
    let p = xy.as_array();
    let w = wet.as_array();
    let n = p.nrows();
    if w.len() != n || p.ncols() != 2 {
        return Err(pyo3::exceptions::PyValueError::new_err("wet_run_inside: xy (n, 2), wet (n,)"));
    }
    if n < 3 {
        return Ok(0.0);
    }
    let mut s = vec![0.0f64; n];
    for i in 1..n {
        s[i] = s[i - 1] + ((p[[i, 0]] - p[[i - 1, 0]]).sq() + (p[[i, 1]] - p[[i - 1, 1]]).sq()).sqrt();
    }
    let (mut best, mut i) = (0.0f64, 0usize);
    while i < n {
        if !w[i] {
            i += 1;
            continue;
        }
        let mut j = i;
        while j + 1 < n && w[j + 1] {
            j += 1;
        }
        if i > 0 && j < n - 1 {
            best = best.max(s[j + 1] - s[i - 1]);
        }
        i = j + 1;
    }
    Ok(best)
}

/// surface.photo_roads: the photo rgb (h, w, 3) with thick lines painted in. segs (m, 4): segment ends in pixel
/// coordinates (column, row; a pixel's centre at +0.5); hw (m,): half widths in pixels; kind (m,): index into colors
/// (k, 4: r g b, opacity). Each kind's coverage is the largest over its segments of clamp(hw - distance + 0.5, 0, 1)
/// (round ends and joints, a one-pixel antialiased edge); the kinds are blended over the photo in index order at their
/// opacity times their coverage (the last kind wins where they overlap).
#[pyfunction]
fn paint_lines<'py>(py: Python<'py>, rgb: PyReadonlyArray3<'py, u8>, segs: PyReadonlyArray2<'py, f64>,
                    hw: PyReadonlyArray1<'py, f64>, kind: PyReadonlyArray1<'py, u8>, colors: PyReadonlyArray2<'py, f32>)
                    -> PyResult<Bound<'py, numpy::PyArray3<u8>>> {
    let img = rgb.as_array();
    let sg = segs.as_array();
    let hw = hw.as_array();
    let kd = kind.as_array();
    let col = colors.as_array();
    let m = sg.nrows();
    if sg.ncols() != 4 || hw.len() != m || kd.len() != m || col.ncols() != 4 || img.shape()[2] != 3 {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "paint_lines: rgb (h, w, 3), segs (m, 4), hw (m,), kind (m,), colors (k, 4)"));
    }
    let k = col.nrows();
    if kd.iter().any(|&v| v as usize >= k) {
        return Err(pyo3::exceptions::PyValueError::new_err("paint_lines: a kind past the colours"));
    }
    let out = py.detach(|| {
        let (h, w) = (img.shape()[0], img.shape()[1]);
        let mut cov = vec![0f32; k * h * w];
        for s in 0..m {
            let (ax, ay, bx, by, r) = (sg[[s, 0]], sg[[s, 1]], sg[[s, 2]], sg[[s, 3]], hw[s]);
            if !(r > 0.0) || !ax.is_finite() || !ay.is_finite() || !bx.is_finite() || !by.is_finite() {
                continue;
            }
            let pad = r + 1.0;
            let c0 = (ax.min(bx) - pad).floor().max(0.0);
            let c1 = (ax.max(bx) + pad).ceil().min(w as f64);
            let r0 = (ay.min(by) - pad).floor().max(0.0);
            let r1 = (ay.max(by) + pad).ceil().min(h as f64);
            if c0 >= c1 || r0 >= r1 {
                continue;
            }
            let (dx, dy) = (bx - ax, by - ay);
            let l2 = dx * dx + dy * dy;
            let base = kd[s] as usize * h * w;
            for j in r0 as usize..r1 as usize {
                let py_ = j as f64 + 0.5;
                for i in c0 as usize..c1 as usize {
                    let px_ = i as f64 + 0.5;
                    let t = if l2 > 0.0 { (((px_ - ax) * dx + (py_ - ay) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
                    let (ex, ey) = (px_ - ax - t * dx, py_ - ay - t * dy);
                    let c = (r - (ex * ex + ey * ey).sqrt() + 0.5).clamp(0.0, 1.0) as f32;
                    let v = &mut cov[base + j * w + i];
                    if c > *v { *v = c; }
                }
            }
        }
        let mut out = img.to_owned();
        for q in 0..k {
            let base = q * h * w;
            let c = [col[[q, 0]], col[[q, 1]], col[[q, 2]]];
            let alpha = col[[q, 3]];
            for j in 0..h {
                for i in 0..w {
                    let a = cov[base + j * w + i] * alpha;
                    if a <= 0.0 { continue; }
                    for ch in 0..3 {
                        let v = out[[j, i, ch]] as f32 * (1.0 - a) + c[ch] * a;
                        out[[j, i, ch]] = (v + 0.5).clamp(0.0, 255.0) as u8;
                    }
                }
            }
        }
        out
    });
    Ok(out.into_pyarray(py))
}

/// farfield.build_tile's adaptive mesh: the right-triangulated irregular network (RTIN, a 4-8 hierarchy, as Mapbox's
/// Martini, but with each triangle's true error: every grid point inside it) of a (2^k + 1)² height grid h [j, i]
/// (j north) whose surface is within max_err (m) of every grid height.
/// Returns (tris (m, 3) int64: grid indices j * n + i, counter-clockwise from +Z; surf (n, n): the mesh's surface at
/// every grid point; the largest |surf - h|). The top split is the SW-NE diagonal and the finest cells split SW-NE
/// where i + j is even, SE-NW where odd (the TerrainBlock's pattern, farfield.torque_split45), so surf on the regular
/// grid triangulation is the mesh's surface exactly. The mesh has no T-junctions (a midpoint's error is at least its
/// children's).
#[pyfunction]
fn rtin_mesh<'py>(py: Python<'py>, h: PyReadonlyArray2<'py, f64>, max_err: f64)
                  -> PyResult<(Bound<'py, PyArray2<i64>>, Bound<'py, PyArray2<f64>>, f64)> {
    let g = h.as_array();
    let n = g.nrows();
    let t = n.wrapping_sub(1);
    if g.ncols() != n || n < 3 || !t.is_power_of_two() {
        return Err(pyo3::exceptions::PyValueError::new_err("rtin_mesh: a (2^k + 1)² grid"));
    }
    let hv: Vec<f64> = g.iter().copied().collect();
    let (tris, surf, worst) = py.detach(|| rtin_core(&hv, n, max_err));
    let m = tris.len();
    let tris = numpy::ndarray::Array2::from_shape_vec((m, 3), tris.into_iter().flatten().collect()).unwrap();
    let surf = numpy::ndarray::Array2::from_shape_vec((n, n), surf).unwrap();
    Ok((tris.into_pyarray(py), surf.into_pyarray(py), worst))
}

/// rtin_mesh's mesh of a (2^k + 1)^2 grid hv (n = 2^k + 1): (tris, surf, worst).
pub(crate) fn rtin_core(hv: &[f64], n: usize, max_err: f64) -> (Vec<[i64; 3]>, Vec<f64>, f64) {
    let t = n - 1;

        let at = |x: usize, y: usize| hv[y * n + x];
        let num = t * t * 2 - 2;
        let parents = num - t * t;
        let mut coords = vec![0usize; num * 4];
        for i in 0..num {
            let mut id = i + 2;
            let (mut ax, mut ay, mut bx, mut by, mut cx, mut cy);
            if id & 1 != 0 {
                ax = 0; ay = 0; bx = t; by = t; cx = t; cy = 0;
            } else {
                ax = t; ay = t; bx = 0; by = 0; cx = 0; cy = t;
            }
            id >>= 1;
            while id > 1 {
                let (mx, my) = ((ax + bx) >> 1, (ay + by) >> 1);
                if id & 1 != 0 {
                    bx = ax; by = ay; ax = cx; ay = cy;
                } else {
                    ax = bx; ay = by; bx = cx; by = cy;
                }
                cx = mx; cy = my;
                id >>= 1;
            }
            coords[i * 4..i * 4 + 4].copy_from_slice(&[ax, ay, bx, by]);
        }
        let mut errors = vec![0f64; n * n];
        for i in (0..num).rev() {
            let (ax, ay, bx, by) = (coords[i * 4], coords[i * 4 + 1], coords[i * 4 + 2], coords[i * 4 + 3]);
            let (mx, my) = ((ax + bx) >> 1, (ay + by) >> 1);
            let cx = (mx + my) as isize - ay as isize;
            let cy = (my + ax) as isize - mx as isize;
            let mid = my * n + mx;
            // the triangle's true error: every grid point inside it against its plane (the hypotenuse midpoint alone
            // let big flat triangles reach up a wall's step: spikes in front of the McGraw-Graben's walls, 2026-10-22)
            let (cxu, cyu) = (cx as usize, cy as usize);
            let (za, zb, zc) = (at(ax, ay), at(bx, by), at(cxu, cyu));
            let (fax, fay, fbx, fby, fcx, fcy) = (ax as f64, ay as f64, bx as f64, by as f64, cx as f64, cy as f64);
            let det = (fbx - fax) * (fcy - fay) - (fby - fay) * (fcx - fax);
            let mut e = 0f64;
            if det != 0.0 {
                let (x0, x1) = (ax.min(bx).min(cxu), ax.max(bx).max(cxu));
                let (y0, y1) = (ay.min(by).min(cyu), ay.max(by).max(cyu));
                for y in y0..=y1 {
                    for x in x0..=x1 {
                        let (fx, fy) = (x as f64, y as f64);
                        let w1 = ((fx - fax) * (fcy - fay) - (fy - fay) * (fcx - fax)) / det;
                        let w2 = ((fbx - fax) * (fy - fay) - (fby - fay) * (fx - fax)) / det;
                        let w0 = 1.0 - w1 - w2;
                        if w0 < -1e-9 || w1 < -1e-9 || w2 < -1e-9 { continue; }
                        let d = (w0 * za + w1 * zb + w2 * zc - hv[y * n + x]).abs();
                        if d > e { e = d; }
                    }
                }
            }
            if e > errors[mid] { errors[mid] = e; }
            if i < parents {
                let (cx, cy) = (cx as usize, cy as usize);
                let l = ((ay + cy) >> 1) * n + ((ax + cx) >> 1);
                let r = ((by + cy) >> 1) * n + ((bx + cx) >> 1);
                errors[mid] = errors[mid].max(errors[l]).max(errors[r]);
            }
        }
        let mut tris: Vec<[i64; 3]> = Vec::new();
        let mut surf = vec![f64::NAN; n * n];
        let mut stack = vec![(0usize, 0usize, t, t, t, 0usize), (t, t, 0, 0, 0, t)];
        while let Some((ax, ay, bx, by, cx, cy)) = stack.pop() {
            let (mx, my) = ((ax + bx) >> 1, (ay + by) >> 1);
            let leg = (ax as isize - cx as isize).abs() + (ay as isize - cy as isize).abs();
            if leg > 1 && errors[my * n + mx] > max_err {
                stack.push((cx, cy, ax, ay, mx, my));
                stack.push((bx, by, cx, cy, mx, my));
                continue;
            }
            let p = [(ax, ay), (bx, by), (cx, cy)];
            let z = [at(ax, ay), at(bx, by), at(cx, cy)];
            let cross = (bx as f64 - ax as f64) * (cy as f64 - ay as f64) - (by as f64 - ay as f64) * (cx as f64 - ax as f64);
            let idx = |k: usize| (p[k].1 * n + p[k].0) as i64;
            tris.push(if cross > 0.0 { [idx(0), idx(1), idx(2)] } else { [idx(0), idx(2), idx(1)] });
            // the plane over the grid points of this triangle (barycentric; edges shared, the same value both sides)
            let (x0, x1) = (ax.min(bx).min(cx), ax.max(bx).max(cx));
            let (y0, y1) = (ay.min(by).min(cy), ay.max(by).max(cy));
            let det = cross;
            for y in y0..=y1 {
                for x in x0..=x1 {
                    let (fx, fy) = (x as f64, y as f64);
                    let w1 = ((fx - ax as f64) * (cy as f64 - ay as f64) - (fy - ay as f64) * (cx as f64 - ax as f64)) / det;
                    let w2 = ((bx as f64 - ax as f64) * (fy - ay as f64) - (by as f64 - ay as f64) * (fx - ax as f64)) / det;
                    let w0 = 1.0 - w1 - w2;
                    if w0 < -1e-9 || w1 < -1e-9 || w2 < -1e-9 { continue; }
                    surf[y * n + x] = w0 * z[0] + w1 * z[1] + w2 * z[2];
                }
            }
        }
        let mut worst = 0f64;
        for k in 0..n * n {
            worst = worst.max((surf[k] - hv[k]).abs());
        }
        (tris, surf, worst)
}

/// The interpreter is about to finalize (server/fast.py's atexit hook, on the thread that finalizes): from now on every
/// other thread coming back to Python through PyO3 (a kernel's detach ending, an attach from a detached thread) parks
/// forever instead, the ones already on their way in let through first (at most wait_s). Returns whether none was left.
/// CPython before 3.14 ended such threads with pthread_exit(), whose forced unwind through the kernel's Rust frames
/// crashed or hung the process at exit (vendor/pyo3-0.30.1/src/internal/exit_guard.rs).
#[pyfunction]
fn begin_exit(_py: Python<'_>, wait_s: f64) -> bool {
    let wait = std::time::Duration::from_secs_f64(if wait_s.is_finite() { wait_s.clamp(0.0, 60.0) } else { 0.0 });
    // SAFETY: the Python<'_> token: this thread is attached
    unsafe { pyo3::exit_guard::begin(wait) }
}

/// begin_exit's bookkeeping, for tests: (threads on top of PyO3 frames, of those detached, attaching now).
#[pyfunction]
fn exit_guard_counts() -> (isize, isize, isize) {
    pyo3::exit_guard::counts()
}

/// A TEST KERNEL, for server/tests/test_exit_guard.py only (no server code calls it): n times, `callback()` with this
/// call's Rust frames under it, then the GIL released and taken back, where a thread parks once the interpreter exits.
/// The callback's exception ends it.
#[pyfunction]
fn exit_guard_test_callback(py: Python<'_>, callback: &Bound<'_, PyAny>, n: usize) -> PyResult<()> {
    for _ in 0..n {
        callback.call0()?;
        py.detach(|| ());
    }
    Ok(())
}

// gil_used = true: pyin.rs's SAFETY argument assumes the GIL (no effect on the abi3-py310 build, which has no
// Py_mod_gil slot; a 3.13+ free-threaded build then re-enables the GIL instead of running the module without it).
#[pymodule(gil_used = true)]
fn earthfast(m: &Bound<'_, PyModule>) -> PyResult<()> {
    childenv::register(m)?;
    m.add_function(wrap_pyfunction!(countrymap::country_codes, m)?)?;
    m.add_function(wrap_pyfunction!(countrymap::country_index, m)?)?;
    mirrorpaths::register(m)?;
    m.add("SR16_ABI", 1)?;                  // (sr16_groups: norway_sr16.ABI)
    m.add_function(wrap_pyfunction!(sr16::sr16_groups, m)?)?;
    m.add("SHOP_WALLS_ABI", 1)?;            // (wall_kerb_gaps: buildings.SHOP_WALLS_ABI)
    m.add_function(wrap_pyfunction!(shopwalls::wall_kerb_gaps, m)?)?;
    m.add_function(wrap_pyfunction!(dirsigns::dirsign_place, m)?)?;
    m.add_function(wrap_pyfunction!(dirsigns::dirsign_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(dirsigns_face::dirsign_set_fonts, m)?)?;
    m.add_function(wrap_pyfunction!(dirsigns_face::dirsign_face, m)?)?;
    m.add_function(wrap_pyfunction!(dirsigns_face::dirsign_town_face, m)?)?;
    manifest::register(m)?;
    m.add("NVDB_SIGNS_ABI", 1)?;            // (nvdb_sign_page, nvdb_sign_facing: nvdb_signs.ABI)
    m.add_function(wrap_pyfunction!(nvdb_signs::nvdb_sign_page, m)?)?;
    m.add_function(wrap_pyfunction!(nvdb_signs::nvdb_sign_facing, m)?)?;
    m.add_function(wrap_pyfunction!(island_ring_rays, m)?)?;
    m.add_function(wrap_pyfunction!(island_band_ring, m)?)?;
    m.add_function(wrap_pyfunction!(island_band_fit, m)?)?;
    m.add_function(wrap_pyfunction!(duplicate_island_bands, m)?)?;
    m.add_function(wrap_pyfunction!(dsm::dsm_ground, m)?)?;
    lifetime::register(m)?;
    m.add_function(wrap_pyfunction!(dsm::dem_ground, m)?)?;
    m.add_function(wrap_pyfunction!(dsm::fill_holes, m)?)?;
    m.add_function(wrap_pyfunction!(roadgeom::dedupe_polyline, m)?)?;
    m.add_function(wrap_pyfunction!(roadsmooth::road_smooth_line, m)?)?;
    mpwire::register(m)?;
    m.add_function(wrap_pyfunction!(roadgeom::curve_deck, m)?)?;
    m.add_function(wrap_pyfunction!(roadgeom::curve_deck_radii, m)?)?;      // (390: BNE_DECK_K_SPEED)
    m.add_function(wrap_pyfunction!(roadgeom::deck_crest_radii, m)?)?;
    riverflow::register(m)?;
    m.add_function(wrap_pyfunction!(underpass::underpass_offsets, m)?)?;
    m.add_function(wrap_pyfunction!(coarseease::ease_coarse, m)?)?;
    m.add_function(wrap_pyfunction!(junctionsnap::snap_junctions, m)?)?;
    m.add_function(wrap_pyfunction!(junctionsnap::hold_junction_corridors, m)?)?;
    vegvines::register(m)?;
    m.add_function(wrap_pyfunction!(bc7_encode_gpu, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelcover::tunnel_cover_roads, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelramp::tunnel_ramp_feet, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelramp::tunnel_open_at_ramps, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelramp::tunnel_open_beside_streets, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelcover::tunnel_cover_roads_over, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelcover::tunnel_cover_askew, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelcover::tunnel_open_in_lanes, m)?)?;
    m.add_function(wrap_pyfunction!(tunnellid::tunnel_end_lids, m)?)?;
    m.add_function(wrap_pyfunction!(tunnellid::tunnel_joint_cover, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelcover::tunnel_street_marks, m)?)?;
    bakepack::register(m)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_chain_nodes, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_portal_cover, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelarms::tunnel_arms_level, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelbore::wall_foot_over_bores, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelbeside::arch_beside, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelstreet::street_runs_over_tubes, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelstreet::hold_streets_over_tubes, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelside::tunnel_side_joins, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelside::tunnel_gap_joins, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelside::tunnel_joint_heights, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelside::tunnel_is_fork, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_squares_across, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelside::tunnel_nodes_between, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelwhole::tunnel_whole_line, m)?)?;
    m.add("TUNNEL_SHAPE_ABI", 4)?;    // (4: LevelLayer.rules carries bridges on past an underpass; fast.ROAD_ABIS: the tunnel kernels' results by name; 2: LevelLayer.rules' tunnel ends too; 3: bridges past an underpass's middle, tunnel_clear_lanes' arrays, the grading at mouths)
    m.add_function(wrap_pyfunction!(tunnelsill::tunnel_sill, m)?)?;
    m.add_function(wrap_pyfunction!(decktube::deck_tube_room, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_side_ground, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_underwater_kinds, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_underwater_land_kinds, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_copy_groups, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_twin_hold, m)?)?;
    m.add_function(wrap_pyfunction!(openclear::tunnel_clear_lanes, m)?)?;
    m.add_function(wrap_pyfunction!(openclear::tunnel_floor_under, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelopen::tunnel_open_rooms, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelopen::tunnel_end_walls, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelopen::tunnel_floor_reach, m)?)?;
    m.add_function(wrap_pyfunction!(tunnellevel::tunnel_level_bores, m)?)?;
    m.add_function(wrap_pyfunction!(tunnellevel::tunnel_level_joined, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_bore_rows, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_twin_shoulders, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_low_mouths, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_row_kinds, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::gradesep_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::gradesep_rails_over_portals, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::gradesep_spans, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::lines_covered, m)?)?;
    shorepoints::register(m)?;
    lowroads::register(m)?;
    m.add_function(wrap_pyfunction!(shore::shore_steps, m)?)?;
    m.add_function(wrap_pyfunction!(shore::carve_segments, m)?)?;
    searaster::register(m)?;
    m.add_function(wrap_pyfunction!(vegmask::mask_polys, m)?)?;
    riverlines::register(m)?;
    m.add_function(wrap_pyfunction!(ambience::audio_nodes, m)?)?;
    m.add_function(wrap_pyfunction!(ambience::audio_biome, m)?)?;
    m.add_function(wrap_pyfunction!(ambience::sound_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(ambience::shore_lines, m)?)?;
    guidemesh::register(m)?;
    turbines::register(m)?;
    m.add_function(wrap_pyfunction!(power::power_line_layout, m)?)?;
    m.add_function(wrap_pyfunction!(lamps::lamp_stations, m)?)?;
    deckcurve::register(m)?;
    m.add_function(wrap_pyfunction!(decks::deck_beside, m)?)?;
    m.add_function(wrap_pyfunction!(decks::deck_end_joins, m)?)?;
    m.add_function(wrap_pyfunction!(tapers::road_tapers, m)?)?;
    m.add_function(wrap_pyfunction!(tapers::taper_widths_along, m)?)?;
    m.add_function(wrap_pyfunction!(tapers::lane_flow, m)?)?;
    m.add_function(wrap_pyfunction!(roadlanes::generated_lanes, m)?)?;
    m.add_function(wrap_pyfunction!(roadlanes::lane_flow_cells, m)?)?;
    m.add_function(wrap_pyfunction!(tapers::lane_shifts, m)?)?;
    m.add_function(wrap_pyfunction!(decks::deck_gaps, m)?)?;
    decks::easing::register(m)?;
    m.add_function(wrap_pyfunction!(decks::deck_tents, m)?)?;
    m.add_function(wrap_pyfunction!(levels::tag_level_ranges, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::gradesep_gather, m)?)?;
    // (2026-11-08: gradesep._spans' rows and lines over the layers as they are; roads._deck_gaps' look round a road)
    m.add_function(wrap_pyfunction!(gradesep::gradesep_select, m)?)?;
    m.add_function(wrap_pyfunction!(gradesep::gradesep_gather_rows, m)?)?;
    m.add_function(wrap_pyfunction!(decks::deck_end_on, m)?)?;
    m.add_function(wrap_pyfunction!(decks::deck_follow_held, m)?)?;
    m.add_function(wrap_pyfunction!(decks::deck_pad, m)?)?;
    deckstacks::register(m)?;
    m.add_function(wrap_pyfunction!(decks::deck_pad_rim, m)?)?;
    m.add_function(wrap_pyfunction!(islands::road_cycles, m)?)?;
    m.add_function(wrap_pyfunction!(ribbons::ribbon_edges, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::mask_segments, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::value_noises, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::pad_cover, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::paint_pads, m)?)?;
    m.add_function(wrap_pyfunction!(spaceclouds::cloud_layer, m)?)?;
    m.add_function(wrap_pyfunction!(spaceclouds::shell_lonlat, m)?)?;
    m.add_function(wrap_pyfunction!(spaceclouds::night_lights, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::photo_ghosts, m)?)?;
    m.add_function(wrap_pyfunction!(groundpaint::dash_pieces, m)?)?;
    m.add_function(wrap_pyfunction!(power::substation_yard, m)?)?;
    m.add_function(wrap_pyfunction!(vegmask::road_segments, m)?)?;
    m.add_function(wrap_pyfunction!(vegmask::disc_max, m)?)?;
    m.add_function(wrap_pyfunction!(vegmask::thin_tops, m)?)?;
    vegcanopy::register(m)?;
    m.add_function(wrap_pyfunction!(points_inside, m)?)?;
    m.add_function(wrap_pyfunction!(polyline_dist, m)?)?;
    m.add_function(wrap_pyfunction!(clear_of, m)?)?;
    m.add_function(wrap_pyfunction!(deck_crossings, m)?)?;
    m.add_function(wrap_pyfunction!(point_inside, m)?)?;
    m.add_function(wrap_pyfunction!(geodetic_to_enu, m)?)?;
    m.add_function(wrap_pyfunction!(enu_to_geodetic, m)?)?;
    m.add_function(wrap_pyfunction!(geodetic_to_enu_c, m)?)?;
    m.add_function(wrap_pyfunction!(enu_to_geodetic_c, m)?)?;
    m.add_function(wrap_pyfunction!(lonlat_to_ecef, m)?)?;
    m.add_function(wrap_pyfunction!(ecef_to_frame, m)?)?;
    m.add_function(wrap_pyfunction!(enu_rings, m)?)?;
    m.add_function(wrap_pyfunction!(enu_bounds, m)?)?;
    // (500: enu_rings / enu_bounds, mapgeom's many-ring conversions)
    m.add_function(wrap_pyfunction!(subpoly::sub_polyline, m)?)?;
    m.add_function(wrap_pyfunction!(subpoly::sub_polylines, m)?)?;
    subpoly::ranges::register(m)?;
    // 695 (tq259, Codex r259-roadfix #1): pool_stations (subpoly::pool_station, where a mapped range fraction lies on a
    // projected line, the pool's metric: roadsys._run_lines' stops; RoadsysSegments(ll=) remaps its ranges by it)
    m.add_function(wrap_pyfunction!(subpoly::pool_stations, m)?)?;
    // (504: roads.sub_polyline and its many-ring batch)
    m.add_function(wrap_pyfunction!(reframe_segs, m)?)?;
    bc7::register(m)?;
    m.add_function(wrap_pyfunction!(inside_blockers, m)?)?;
    m.add_function(wrap_pyfunction!(densify, m)?)?;
    m.add_function(wrap_pyfunction!(measure_row, m)?)?;
    m.add_function(wrap_pyfunction!(measure_row32, m)?)?;
    m.add_function(wrap_pyfunction!(grade_points, m)?)?;
    m.add_function(wrap_pyfunction!(grade_points_binned, m)?)?;
    m.add_function(wrap_pyfunction!(bank_profile, m)?)?;
    m.add_function(wrap_pyfunction!(resample, m)?)?;
    m.add_function(wrap_pyfunction!(tunnel_sections, m)?)?;
    m.add_function(wrap_pyfunction!(tunnel_sections_cover, m)?)?;
    m.add_function(wrap_pyfunction!(tunnel_sections_buried, m)?)?;
    m.add_function(wrap_pyfunction!(smooth_profile, m)?)?;
    m.add_function(wrap_pyfunction!(chain_extensions, m)?)?;
    m.add_function(wrap_pyfunction!(route_samples, m)?)?;
    m.add_function(wrap_pyfunction!(node_parts, m)?)?;
    m.add_function(wrap_pyfunction!(median_profile, m)?)?;
    m.add_function(wrap_pyfunction!(seg_dist_min, m)?)?;
    m.add_function(wrap_pyfunction!(contains_points, m)?)?;
    rock_inputs::register(m)?;
    m.add_function(wrap_pyfunction!(mip_levels, m)?)?;
    m.add_function(wrap_pyfunction!(srgb_monotonic, m)?)?;
    m.add_function(wrap_pyfunction!(loop_crossed, m)?)?;
    m.add_function(wrap_pyfunction!(loop_crossed_any, m)?)?;
    m.add_function(wrap_pyfunction!(any_within, m)?)?;
    m.add_function(wrap_pyfunction!(shared_walls, m)?)?;
    m.add_function(wrap_pyfunction!(tangents, m)?)?;
    m.add_function(wrap_pyfunction!(terrarium_heights, m)?)?;
    m.add_function(wrap_pyfunction!(bilinear_grid, m)?)?;
    m.add_function(wrap_pyfunction!(bilinear_tiles, m)?)?;
    m.add_function(wrap_pyfunction!(segment_crossings_g, m)?)?;
    m.add_function(wrap_pyfunction!(triangulate, m)?)?;
    m.add_function(wrap_pyfunction!(clean_ring_core, m)?)?;
    m.add_function(wrap_pyfunction!(py_hypot_test, m)?)?;
    m.add_function(wrap_pyfunction!(oriented_box_core, m)?)?;
    m.add_function(wrap_pyfunction!(hash01_test, m)?)?;
    m.add_function(wrap_pyfunction!(hash01, m)?)?;
    deckpath::register(m)?;
    m.add_function(wrap_pyfunction!(chaingraph::chain_graph, m)?)?;
    m.add_function(wrap_pyfunction!(chaingraph::deck_paths, m)?)?;
    deckbranches::register(m)?;
    m.add_function(wrap_pyfunction!(chaingraph::deck_constraints, m)?)?;
    m.add_function(wrap_pyfunction!(building_walls, m)?)?;
    m.add_function(wrap_pyfunction!(float_predictor_f32, m)?)?;
    cog::register(m)?;
    m.add_function(wrap_pyfunction!(segment_crossings, m)?)?;
    m.add_function(wrap_pyfunction!(under_decks, m)?)?;
    m.add_function(wrap_pyfunction!(road_through, m)?)?;
    m.add_function(wrap_pyfunction!(face_normal_sum, m)?)?;
    m.add_function(wrap_pyfunction!(first_use, m)?)?;
    cdaebody::register(m)?;
    cdaeshade::register(m)?;
    m.add_function(wrap_pyfunction!(meshparts::mesh_parts, m)?)?;
    cdaeshape::register(m)?;
    m.add_function(wrap_pyfunction!(meshparts::mesh_slots, m)?)?;
    m.add("MESH_VERTICES_MAX", meshparts::MAX_VERTICES)?;
    m.add("SNAP_JUNCTIONS_ABI", 2)?;        // (2: snap_junctions' oneway; grading._Junctions checks it)
    cdaematerials::register(m)?;
    m.add_function(wrap_pyfunction!(mesh_part_ends, m)?)?;
    m.add_function(wrap_pyfunction!(near_crossers, m)?)?;
    m.add_function(wrap_pyfunction!(clip_polyline, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_name, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_info, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_last, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_stats, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_note_pose, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_gate, m)?)?;
    m.add_function(wrap_pyfunction!(gpu_trim, m)?)?;
    m.add_function(wrap_pyfunction!(seam_detect_gpu, m)?)?;
    m.add_function(wrap_pyfunction!(bc1_encode_gpu, m)?)?;
    colormatch::register(m)?;
    m.add_function(wrap_pyfunction!(colormatch::colour_dilate, m)?)?;
    m.add_function(wrap_pyfunction!(rf_pass, m)?)?;
    m.add_function(wrap_pyfunction!(vmedian, m)?)?;
    m.add_function(wrap_pyfunction!(bc1_encode, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_warp, m)?)?;
    m.add_function(wrap_pyfunction!(seam_pass, m)?)?;
    m.add_function(wrap_pyfunction!(view_distances, m)?)?;
    m.add_function(wrap_pyfunction!(road_corridors, m)?)?;
    deshadow::register(m)?;
    m.add_function(wrap_pyfunction!(deshadow::shadow_box, m)?)?;
    m.add_function(wrap_pyfunction!(deshadow::shadow_normals, m)?)?;
    m.add_function(wrap_pyfunction!(horizon_steps, m)?)?;
    m.add_function(wrap_pyfunction!(tunnel_holes, m)?)?;
    m.add_function(wrap_pyfunction!(arch_raise_part, m)?)?;
    m.add_function(wrap_pyfunction!(subdivide_tris, m)?)?;
    m.add_function(wrap_pyfunction!(deck_edges_covered, m)?)?;
    m.add_function(wrap_pyfunction!(points_near_segments, m)?)?;
    m.add_function(wrap_pyfunction!(openclear::over_tunnel, m)?)?;
    m.add_function(wrap_pyfunction!(openclear::over_tunnels, m)?)?;
    m.add_function(wrap_pyfunction!(veg_rows_json, m)?)?;
    m.add_function(wrap_pyfunction!(follow_tris, m)?)?;
    m.add_function(wrap_pyfunction!(sharp_probes, m)?)?;
    m.add_function(wrap_pyfunction!(sharp_cuts, m)?)?;
    m.add_function(wrap_pyfunction!(tight_bends, m)?)?;
    m.add_function(wrap_pyfunction!(fold_clearance, m)?)?;
    m.add_function(wrap_pyfunction!(regional_groups, m)?)?;
    m.add_function(wrap_pyfunction!(clip_segments, m)?)?;
    m.add_function(wrap_pyfunction!(first_probe_near_lines, m)?)?;
    m.add_function(wrap_pyfunction!(grid_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(points_on_tris, m)?)?;
    m.add_function(wrap_pyfunction!(wet_run_inside, m)?)?;
    m.add_function(wrap_pyfunction!(paint_lines, m)?)?;
    m.add_function(wrap_pyfunction!(photofill::fill_photo, m)?)?;
    m.add_function(wrap_pyfunction!(rtin_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(medians::median_modules, m)?)?;
    m.add_function(wrap_pyfunction!(medians::median_rows, m)?)?;
    m.add_function(wrap_pyfunction!(medianseat::median_seat, m)?)?;
    m.add_function(wrap_pyfunction!(skinholes::tris_outside_holes, m)?)?;
    navprofile::register(m)?;
    signgeometry::register(m)?;
    m.add_function(wrap_pyfunction!(speedsigns::speed_sign_place, m)?)?;
    m.add_function(wrap_pyfunction!(speedsigns::speed_sign_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(deautobahn::autobahn_signs, m)?)?;
    m.add_function(wrap_pyfunction!(deautobahn::autobahn_columns, m)?)?;
    m.add("AUTOBAHN_LANE_M", deautobahn::layout::LANE_M)?;     // (the lane width its layouts stand on; deautobahn.py checks it)
    m.add_function(wrap_pyfunction!(roadsigns::road_sign_place, m)?)?;
    m.add_function(wrap_pyfunction!(roadsigns::road_sign_mesh, m)?)?;
    cacheindex::register(m)?;
    m.add_function(wrap_pyfunction!(dejunction::de_stretch, m)?)?;
    m.add_function(wrap_pyfunction!(dejunction::de_junction, m)?)?;
    m.add_function(wrap_pyfunction!(speedsigns::speed_sign_general, m)?)?;
    threedshape::register(m)?;
    threedyaw::register(m)?;
    m.add_class::<cachemap::CoverIndex>()?;
    terrainkey::register(m)?;
    terraintex::register(m)?;
    m.add_function(wrap_pyfunction!(cachemap::cover_rect_tiles, m)?)?;
    m.add_function(wrap_pyfunction!(abutfill::abut_between, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::area_tiles, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::area_km2, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::keys_in_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::corridor_tiles, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::corridor_size, m)?)?;
    m.add_function(wrap_pyfunction!(areacover::keys_in_cover, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::las_decode, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::roadz_match, m)?)?;
    nvdb_widths::register(m)?;
    m.add_function(wrap_pyfunction!(roadz::profile_clean, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::deck_lidar, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::deck_blend, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::lidar_gap_stretch, m)?)?;
        // 261: tier_crossing_runs (roadz.observed: a deck of another tier only crossing, glki6's PR #1171) and
        // pixel_corridor (roadzhk: the DSM pixels round a deck line, glki6's PR #1180)
    m.add_function(wrap_pyfunction!(roadz::tier_crossing_runs, m)?)?;
    m.add_function(wrap_pyfunction!(roadz::pixel_corridor, m)?)?;
    gantryplan::register(m)?;
    geo_frame::register(m)?;
    tilesearch::register(m)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_tile_of, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_tile_info, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_tile_quad, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_tiles_near, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_quad_dist, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_tiles_dist, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_world_map, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_world_to_geodetic, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_world_to_latlon, m)?)?;
    m.add_function(wrap_pyfunction!(geotiles::geo_placement, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_global_select, m)?)?;
    m.add_function(wrap_pyfunction!(gravity::gravity_row_sums_f32, m)?)?;
    m.add_function(wrap_pyfunction!(gravity::gravity_row_sums_f64, m)?)?;
    gravity::normal_binding::register(m)?;
    gravity::radial::register(m)?;
    gravity::field::register(m)?;
    m.add_function(wrap_pyfunction!(polyproject::polyline_project, m)?)?;
    m.add_function(wrap_pyfunction!(lanesections::geodesic_lengths, m)?)?;
    m.add_function(wrap_pyfunction!(lanesections::lane_runs, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_box_cover, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_overlap_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_global_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_global_size, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_normal_err, m)?)?;
    m.add_function(wrap_pyfunction!(farglobal::far_clip_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(geocontent::geo_owns, m)?)?;
    m.add_function(wrap_pyfunction!(geocontent::clip_tris_convex, m)?)?;
    m.add_function(wrap_pyfunction!(modelbridge::model_bridge_approach, m)?)?;
    m.add("MODEL_BRIDGE_ABI", 1)?;   // (threedmr.bridge_approach_kernel; fast.ROAD_ABIS)
    m.add_function(wrap_pyfunction!(f32z::f32_pack, m)?)?;
    photopng::register(m)?;
    m.add_function(wrap_pyfunction!(f32z::f32_unpack, m)?)?;
    demmirror::register(m)?;
    m.add_function(wrap_pyfunction!(packz::zstd_pack, m)?)?;
    m.add_function(wrap_pyfunction!(packz::zstd_unpack, m)?)?;
    cdaereader::register(m)?;
    terraingrids::register(m)?;
    m.add_function(wrap_pyfunction!(cdaez::cdae_pack, m)?)?;
    m.add_function(wrap_pyfunction!(cdaez::cdae_unpack, m)?)?;
    m.add_function(wrap_pyfunction!(geocontent::cdae_zstats, m)?)?;
    m.add_function(wrap_pyfunction!(geocontent::cdae_shear, m)?)?;
    m.add_function(wrap_pyfunction!(geocontent::clip_segments_convex, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::sidewalk_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::sidewalk_normals, m)?)?;
    m.add_function(wrap_pyfunction!(farcontent::bridge_slabs, m)?)?;
    bc1fast::register_photo(m)?;
    m.add_function(wrap_pyfunction!(finished_tile::read_finished_tile, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::photo_resize, m)?)?;
    m.add_class::<photomesh::PhotoGrid>()?;
    m.add_function(wrap_pyfunction!(photomesh::season_metres, m)?)?;
    m.add_class::<photomesh::SourceMesh>()?;
    m.add_class::<fartex::PhotoCanvas>()?;
    m.add_function(wrap_pyfunction!(fartex::photo_colour_gain, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::finish_far_photo, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::match_colours, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::cut_ground, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::core_tiles, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::season_img, m)?)?;
    m.add_class::<snowlook::SnowLook>()?;
    surfacephoto::register(m)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_ela, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_evergreen, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_perm_possible, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_lakes_in, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_ice_as_read, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snowlook_selftest, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::snow_water_grids, m)?)?;
    m.add_function(wrap_pyfunction!(snowlook::near_ice_points, m)?)?;
    m.add("NEAR_ICE_ABI", snowlook::NEAR_ICE_ABI)?;  // (server/seaice.py: near_ice_points and SnowLook.lake_sheet)
    m.add("SNOW_WATER_REACH", snowlook::REACH)?;    // (snowcover.WATER_PAD)
    m.add("SNOWLOOK_ABI", snowlook::ABI)?;   // (fast.SNOWLOOK_ABI: SnowLook's interface by name: the lake ice branch built more than one 713)
    m.add_function(wrap_pyfunction!(fartex::dds_levels, m)?)?;
    m.add_function(wrap_pyfunction!(leafon::season_amounts, m)?)?;
    m.add_function(wrap_pyfunction!(phenology::leaf_calendar, m)?)?;
    m.add_function(wrap_pyfunction!(leafon::leaf_on, m)?)?;
    m.add_function(wrap_pyfunction!(leafon::leaf_fields, m)?)?;
    m.add_function(wrap_pyfunction!(leafon::leaf_blend, m)?)?;
    m.add_function(wrap_pyfunction!(photojpeg::photo_jpeg, m)?)?;
    m.add_function(wrap_pyfunction!(fartex::jpeg_rgb, m)?)?;
    m.add_class::<traffic::Routes>()?;
    riverindex::register(m)?;
    latechanges::register(m)?;
    m.add_class::<clearance::Clearance>()?;
    m.add_class::<clearance::DeckLevels>()?;
    m.add_function(wrap_pyfunction!(dirtsteps::dirt_step_clamp, m)?)?;
    m.add_class::<dirtnoise::DirtNoise>()?;
    m.add_function(wrap_pyfunction!(gridinterp::grid_bilinear2, m)?)?;
    m.add_function(wrap_pyfunction!(streetlabels::polyline_label_points, m)?)?;
    launchchoice::register(m)?;
    m.add_function(wrap_pyfunction!(levels::bridge_level_spans, m)?)?;
    subpoly::intervals::register(m)?;
    m.add_class::<classgrid::ClassGridCache>()?;
    m.add_class::<classgrid::ClassGridPlan>()?;
    m.add_function(wrap_pyfunction!(classgrid::class_grid_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(s3_dualstack_url, m)?)?;
    linuxchoice::register(m)?;
    workerinit::register(m)?;
    m.add_function(wrap_pyfunction!(carriageways::carriageway_profiles, m)?)?;
    m.add_function(wrap_pyfunction!(mdhtml::md_html, m)?)?;
    m.add("PRIVACY_REGION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(privacyregion::privacy_region, m)?)?;
    m.add_function(wrap_pyfunction!(privacyregion::privacy_decide, m)?)?;
    telemetry::register(m)?;
    steamoptions::register(m)?;
    steamlaunch::register(m)?;
    // the launcher's -noLoadShaderCache rule (tq 781): its own ABI constant; without it the launcher passes the flag
    #[cfg(unix)]
    shaderstamp::register(m)?;
    localization::register(m)?;
    m.add_function(wrap_pyfunction!(perfclean::perf_clean, m)?)?;
    m.add_function(wrap_pyfunction!(perfclean::perf_step, m)?)?;
    m.add_function(wrap_pyfunction!(perfclean::perf_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(perfclean::proc_tree, m)?)?;
    process::register(m)?;
    // (PR #861, zolaski333: power-line tower avoidance in one native call per tower)
    m.add_function(wrap_pyfunction!(power::power_off_roads, m)?)?;
    // (bridge chain solving: _merge_overlaps' pair pulls, _ground_pins)
    deckmerge::overlap::register(m)?;
    m.add_function(wrap_pyfunction!(deckmerge::deck_merge_round, m)?)?;
    m.add_function(wrap_pyfunction!(deckmerge::deck_ground_pins, m)?)?;
    bridgechain::register(m)?;
    m.add_function(wrap_pyfunction!(waytags::way_tag_rows, m)?)?;
    m.add_function(wrap_pyfunction!(waytags::lane_parts, m)?)?;
    m.add_function(wrap_pyfunction!(underdeck::deck_capped, m)?)?;
    m.add("DECK_CAP_ABUT", true)?;
    m.add_function(wrap_pyfunction!(underdeck::bank_top, m)?)?;
    m.add_function(wrap_pyfunction!(underdeck::bank_top_of, m)?)?;
    m.add_function(wrap_pyfunction!(bridgepiers::open_road, m)?)?;
    m.add("BRIDGE_ENDS_ABI", 3)?;    // (bank_top_of, 3: bridge_forks, bridge_span_beside: grading._bridge_ends; open_road: roads._open_tunnels)
    m.add("RAIL_DECKS_ABI", 1)?;     // (rail_seam_couple_decks, rail_deck_rooms: railways.decks_native)
    m.add_function(wrap_pyfunction!(girders::girder_tops, m)?)?;
    m.add_function(wrap_pyfunction!(surveyage::survey_older, m)?)?;
    m.add_function(wrap_pyfunction!(surveyage::survey_older_at, m)?)?;
    m.add_function(wrap_pyfunction!(townsigns_de::town_sign_snap, m)?)?;
    m.add_function(wrap_pyfunction!(townsigns_de::town_sign_select, m)?)?;
    m.add_function(wrap_pyfunction!(gradeguard::grade_guard, m)?)?;
    m.add_function(wrap_pyfunction!(railseam::rail_seam_couple, m)?)?;
    m.add_function(wrap_pyfunction!(roofs::heightfield_roof, m)?)?;
    m.add_function(wrap_pyfunction!(model_lod::model_lod_sizes, m)?)?;
    m.add("MODEL_LOD_ABI", model_lod::MODEL_LOD_ABI)?;     // (threedmr._model_lod_kernel checks it)
    m.add_function(wrap_pyfunction!(roofs::slope_wall_floors, m)?)?;
    m.add_function(wrap_pyfunction!(roofs::triangulate_holes, m)?)?;
    m.add_function(wrap_pyfunction!(roofs::skeleton_roof, m)?)?;
    m.add_function(wrap_pyfunction!(roofs::skeleton_roof_uv, m)?)?;
    m.add_function(wrap_pyfunction!(roofs::sky_walls, m)?)?;
    m.add_class::<frontage::FrontageCoverage>()?;
    // (roads.level_ranges' rules a layer at a time: _skew_decks, _deck_gaps, _lidar_gaps, the grade separations' merge,
    // lidar_gap_candidates)
    m.add_class::<levelrules::LevelLayer>()?;
    m.add_function(wrap_pyfunction!(levelrules::level_extras, m)?)?;
    m.add_function(wrap_pyfunction!(levelrules::tunnel_ends_elsewhere, m)?)?;
    // 176: roofs::heightfield_roof; 177: roofs::triangulate_holes; 178: frontage::FrontageCoverage (PR #505's paved
    // frontages and European sidewalks: frontage_geometry.Coverage) beside them; 179: roofs::skeleton_roof; 180: its gables;
    // 181: grade_points' road ranks (rk, rank_fade, rank_height_fade: PR #1050)
    m.add_function(wrap_pyfunction!(roofphoto::roof_photo_colours, m)?)?;
    // 182: roofphoto::roof_photo_colours (buildings.RoofPhoto: roof colours from the cached orthophoto)
    m.add_function(wrap_pyfunction!(bdtopo::bdtopo_points, m)?)?;
    m.add_function(wrap_pyfunction!(bdtopo::bdtopo_match, m)?)?;
    m.add_function(wrap_pyfunction!(bdtopo::bdtopo_unmatched, m)?)?;     // (PR #1422: needs the next VERSION)
    m.add_function(wrap_pyfunction!(hedgerows::hedge_items, m)?)?;       // (PR #1425: likewise)
    // 183: bdtopo::bdtopo_points,
    // bdtopo::bdtopo_match (France's measured buildings, server/bdtopo.py: PR #456's BD TOPO join, ported)
    // 184: building_walls' vary / win_cells (wall_cells: the night windows' cells, PR #916 reworked)
    // 185: levelrules (LevelLayer: rules / near / lidar_lines, level_extras: roads.level_ranges' rules per
    // layer; deck_gaps_round, seg_hits, ends_near and tunnel_reach folded into them)
    pins::register(m)?;
    m.add_function(wrap_pyfunction!(nycmassing::nyc_massing_match, m)?)?;
    // 186: nycmassing::nyc_massing_match (New York's measured massing, server/nycmassing.py: the 2014 3-D Building
    // Model's records joined to the map's footprints)
    m.add_function(wrap_pyfunction!(rooftop::roof_kit, m)?)?;
    // 187: rooftop::roof_kit (buildings._clutter: penthouses, stair / lift bulkheads and rooftop units on flat roofs)
    m.add_function(wrap_pyfunction!(devctx::dev_building_bits, m)?)?;
    m.add_function(wrap_pyfunction!(devctx::dev_land_bits, m)?)?;
    m.add_function(wrap_pyfunction!(devctx::dev_pois, m)?)?;
    m.add_class::<devctx::DevContext>()?;
    m.add_function(wrap_pyfunction!(furnstations::furniture_stations, m)?)?;
    apppaths::register(m)?;
    m.add_function(wrap_pyfunction!(delineators::delineator_rows, m)?)?;
    m.add_function(wrap_pyfunction!(delineators::delineator_curvature, m)?)?;
    // 188: devctx (development.py's Context whole: dev_building_bits / dev_land_bits / dev_pois, the labels of a
    // Features in one call; DevContext, the tile's raster and its batched samples); furnstations::furniture_stations
    // (furniture._stations: a sidewalk run's stations with their k arc lengths, one call per run)
    m.add_class::<specs::RoadRules>()?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_styles, m)?)?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_layer_rows, m)?)?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_to_frame, m)?)?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_back, m)?)?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_rows, m)?)?;
    m.add_function(wrap_pyfunction!(gsrows::gradesep_underpasses, m)?)?;
    // 189: specs::RoadRules (roads.road_specs / bridge_specs / tunnel_specs / _structure_width / dual_carriageways a
    // layer at a time; carriageway, ring_width, dual_cap, switchbacks, _ramp_junction) and gsrows (gradesep._layer_rows,
    // _to_frame, _rows / _owners, _underpasses and _spans' back mapping)
    m.add_function(wrap_pyfunction!(deckcover::deck_ground_cover, m)?)?;
    m.add_function(wrap_pyfunction!(deckground::deck_ground_probe, m)?)?;
    m.add_function(wrap_pyfunction!(deckground::deck_ground_fit, m)?)?;
    m.add_function(wrap_pyfunction!(deckground::deck_ground_apply, m)?)?;
    // 190: deckground (grading.DECK_GROUND_*: a bridge the elevation holds under a mapped deck taken out of the ground,
    // GitHub #1098)
    // 191: building_walls' shop_edges (a shop's ground floor on its street walls only)
    // 193: regional_groups' med / g_med (the Mediterranean basin's trees)
    m.add_function(wrap_pyfunction!(planends::plan_ends_near, m)?)?;
    m.add_function(wrap_pyfunction!(planends::plan_bridges_joined, m)?)?;
    m.add_function(wrap_pyfunction!(planends::plan_bridge_chain, m)?)?;
    m.add_function(wrap_pyfunction!(planends::bridge_forks, m)?)?;
    m.add_function(wrap_pyfunction!(planends::bridge_span_beside, m)?)?;
    m.add_function(wrap_pyfunction!(wallsindex::walls_index, m)?)?;
    m.add_function(wrap_pyfunction!(roadwalls::road_near_cells, m)?)?;
    m.add_function(wrap_pyfunction!(roadwalls::road_walls, m)?)?;
    // 194: planends (grading's bridge-end queries a cell's plan ends at a time: _ends_near, bridge_chain, the joined
    // ends of bridge_lifts / bridge_chain_ends_free); geodetic_to_enu_c / enu_to_geodetic_c (one height for all: the
    // conversions without a broadcast array); lonlat_to_ecef / ecef_to_frame (a layer's ECEF kept, Features.xy_in in
    // another frame by the rotation alone); wallsindex (roadwidth.Walls' bucket index)
    // 197: building_walls' shop_band (an office tower's lobby sheet)
    mpshare::register(m)?;
    m.add_function(wrap_pyfunction!(mappedlamps::lamp_road_yaw, m)?)?;
    m.add_function(wrap_pyfunction!(mappedlamps::points_along, m)?)?;
    // 199: mappedlamps (the mapped street lamps' arms toward their road, the mapped points along each road; 198 is
    // another branch's)
    // 198: reframe_segs (roadwidth's walls in another cell's frame in one pass)
    m.add_function(wrap_pyfunction!(vegclumps::veg_clumps, m)?)?;
    m.add_function(wrap_pyfunction!(vegclumps::field_lattice, m)?)?;
    m.add_function(wrap_pyfunction!(vegclumps::edge_axis, m)?)?;
    // 201: vegclumps (vegetation: the stock clump trees in a forest's far rings, GitHub #1074; field_lattice: the
    // orchards', vineyards' and hay bales' rows; edge_axis: the way a field's rows run); regional_groups' zone / ext
    // (Australia's eucalypts, temperate Europe's riverside poplars, North America's creosote bushes)
    // 200: places (solar farms, container stacks, trailer parks: area_grid; port cranes: edge_spots; marina boats:
    // berths; mapped street furniture off the carriageways: street_points)
    placedetails::register(m)?;
    m.add_function(wrap_pyfunction!(places::area_grid, m)?)?;
    m.add_function(wrap_pyfunction!(places::edge_spots, m)?)?;
    m.add_function(wrap_pyfunction!(places::berths, m)?)?;
    m.add_function(wrap_pyfunction!(places::street_points, m)?)?;
    m.add_function(wrap_pyfunction!(places::outline_panels, m)?)?;

    m.add_function(wrap_pyfunction!(places::roof_corners, m)?)?;
    m.add_function(wrap_pyfunction!(places::grid_marks, m)?)?;
    signlayout::register(m)?;
    roaddelivery::register(m)?;
    directions::register(m)?;
    geocode_providers::register(m)?;
    geocode_ranking::register(m)?;
    tileownership::register(m)?;
    geopoint::register(m)?;
    groundahead::register(m)?;
    lateareas::register(m)?;
    map_labels::register(m)?;
    place_names::register(m)?;
    placecandidates::register(m)?;
    places_api::register(m)?;
    highwayroutes::register(m)?;
    routeahead::register(m)?;
    routegeometry::register(m)?;
    routestations::register(m)?;
    routeprovider::register(m)?;
    routeresponse::register(m)?;
    shieldspacing::register(m)?;
    m.add_function(wrap_pyfunction!(roadwear::wear_plan, m)?)?;
    roadsettings::register(m)?;
    roadrevision::py::register(m)?;
    // 202: roadwear (wear_plan: tyre polish, concrete joints, cracks, patches, manholes, oil spots along a tile's roads)
    m.add_function(wrap_pyfunction!(roadtone::paint_lines_toned, m)?)?;
    // 203: roadtone (paint_lines_toned: the roads painted into the photo in its own pavement's tone)
    m.add_function(wrap_pyfunction!(roadtone::paint_cover_toned, m)?)?;
    // 204: paint_cover_toned (lots and pads in the photo's own tone)
    // 204: dirsigns_face::dirsign_town_face (a station's name board: name and subtitle on one face, the bus and
    // railway stations' signs; PR #1106 / #1023, their 188)
    // 205: the night's 204s at once (roadtone::paint_cover_toned and dirsigns_face::dirsign_town_face, two branches)
    m.add_function(wrap_pyfunction!(pmtiles::pmt_tile_id, m)?)?;
    m.add_function(wrap_pyfunction!(pmtiles::pmt_header, m)?)?;
    m.add_function(wrap_pyfunction!(pmtiles::pmt_find, m)?)?;
    m.add_function(wrap_pyfunction!(pmtiles::pmt_layer, m)?)?;
    m.add_function(wrap_pyfunction!(pmtiles::pmt_unplaced, m)?)?;
    // 206: pmtiles (Overture's own PMTiles archives: header, directories, MVT decode, a cell's layer whole from its
    // tiles, server/pmtiles.py; 205 left to another branch)
    // 207: farglobal::far_normal_err and far_global_mesh's 11th value err_n (the far terrain's pixel-error LOD, the
    // lodPx setting; another branch's 206)
    // 208: roofs::slope_wall_floors (the walls above a heightfield roof's eave in floor bands of the window sheet)
    m.add_function(wrap_pyfunction!(railbeds::rail_bed_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(railbeds::rail_join_beds, m)?)?;
    // 209: railbeds (railprofile.smooth / join_beds: a node window's ground beds smoothed and its switches joined, in
    // one call each; that branch's 206)
    pages::register(m)?;
    m.add_function(wrap_pyfunction!(osmtagshards::otg_decode, m)?)?;
    // 210: osmtagshards (otg_decode: a tile of the weekly OSM road tag shards, tools/build_osm_tag_shards.py,
    // server/osmtagshards.py; that branch's 207)
    m.add_function(wrap_pyfunction!(planset::plan_nearest_on, m)?)?;
    m.add_function(wrap_pyfunction!(planset::plan_weld, m)?)?;
    m.add_function(wrap_pyfunction!(planset::plan_pack, m)?)?;
    m.add_function(wrap_pyfunction!(planset::plan_pack_near, m)?)?;
    m.add_function(wrap_pyfunction!(planset::plan_merge, m)?)?;
    m.add_function(wrap_pyfunction!(junctions::junctions_find, m)?)?;
    // 211: planset (grading's plan-set merge: weld_continuations, trim_side_mouths, PlanPack and its near, _nearest_on)
    // 212: planset::plan_merge (_plan_set's weld, trim and pack at once, one reading of the plans)
    // 213: packz::zstd_pack / zstd_unpack (the revisit cache's pack records, server/revisitpack.py; that branch's 171)
    // 214: junctions::junctions_find (junctions.find: corners, cuts, crosswalks, ramps in one call)
    m.add_class::<reach::RoadReach>()?;
    m.add_function(wrap_pyfunction!(reach::reach_tile_keys, m)?)?;
    // 215: reach (RoadReach: the drivable roads near a fast car as a graph and its time-to-reach tree;
    // reach_tile_keys: the geotiles along a tree in its order; server/reach.py; that branch's 211)
    // 216: gradebins (grade_points_binned: the corridor apply by fine bins, bit for bit grade_points' heights,
    // without the GIL; grade_points itself on the same pair arithmetic, without the GIL too; that branch's 211)
    // 217: planset::plan_merge trims the trimmed plans' banks / widens with their lines (tbank / twiden; a bank left
    // as long as the untrimmed line read the next plans' values in the pack); plan_trim_mouths gone (unused)
    farpvs::prepare::register(m)?;
    m.add_function(wrap_pyfunction!(farpvs::far_pvs, m)?)?;
    m.add_function(wrap_pyfunction!(farpvs::far_pvs_tex_px, m)?)?;
    // 218: farpvs::far_pvs (the far field's potentially visible set: far tiles hidden behind terrain keep a small
    // texture, earthd FAR_PVS; that branch's 212)
    // 219: l0roads / groundphoto (that branch's 171)
    // (L0 roads: a provisional block's road corridors flattened before any road plan, l0roads.py)
    m.add_function(wrap_pyfunction!(l0roads::l0_flatten, m)?)?;
    // (L0 ground: a teleport's first block's stand-in photo from its own ground layers, earthd.write_ground_base)
    m.add_function(wrap_pyfunction!(groundphoto::ground_photo, m)?)?;
    // 220: layerfold (layer_stats / layer_fold: a block's rarely used ground layers folded into the ones around them,
    // surface.fold_layers: fewer terrain materials per .ter, a cheaper texture-array rebuild at the swap)
    m.add_function(wrap_pyfunction!(layerfold::layer_stats, m)?)?;
    m.add_function(wrap_pyfunction!(layerfold::layer_fold, m)?)?;
    // 221: the stations' small geometry (busstations.contains / dist_to_path, railstations._crossings): stationgeom (that branch's 222)
    imagerymask::register(m)?;
    mapscreen::register(m)?;
    m.add_function(wrap_pyfunction!(stationgeom::station_contains, m)?)?;
    m.add_function(wrap_pyfunction!(stationgeom::station_path_dist, m)?)?;
    m.add_function(wrap_pyfunction!(stationgeom::station_crossings, m)?)?;
    // 230: road_smooth_g2 (roadsmooth.py: the roads curvature continuous, spirals into and out of the arcs; pins)
    m.add_function(wrap_pyfunction!(roadsmooth::road_smooth_g2, m)?)?;
    // 231: roadsurf (road_photo_surface: an untagged minor road's surface from the aerial's z17 tiles on the disk,
    // against the same photo's mapped paved / unpaved roads, server/roadsurf.py); roadtone's tone rows may carry a
    // kind's own sample luma cap and a light-pavement (concrete) band (paint_lines_toned / paint_cover_toned)
    m.add_function(wrap_pyfunction!(roadsurf::road_photo_surface, m)?)?;
    // 234: corridor::plan_share_corridors (grading.share_corridors: roads whose carriageways touch or overlap side by
    // side agree in height there, a smoothing spline along each; GitHub #1043, #1045)
    m.add_function(wrap_pyfunction!(corridor::plan_share_corridors, m)?)?;
    // 235: roadsmooth.smooth's layer steps (road_connector_pins, road_smooth_rebuild, road_smooth_fractions: its
    // Python round the line kernels was most of the smoothing's CPU)
    m.add_function(wrap_pyfunction!(roadsmooth::road_connector_pins, m)?)?;
    // 594: roadsmooth.smooth's lines rounded one at a time with their switch pins, in one call (road waits)
    m.add_function(wrap_pyfunction!(roadsmooth::road_smooth_pinned_many, m)?)?;
    m.add_function(wrap_pyfunction!(roadsmooth::road_smooth_rebuild, m)?)?;
    m.add_function(wrap_pyfunction!(roadsmooth::road_smooth_fractions, m)?)?;
    // (and lanesections.split's new layer: lane_split_coords / lane_split_rules)
    m.add_function(wrap_pyfunction!(lanesections::lane_split_coords, m)?)?;
    m.add_function(wrap_pyfunction!(lanesections::lane_split_rules, m)?)?;
    // (and levelways.promote: level_ways_promote)
    m.add_function(wrap_pyfunction!(levelways::level_ways_promote, m)?)?;
    // (and roadmesh's per-ribbon rounds: deck_trim_overlaps, keep_up_mask, shared_points)
    m.add_function(wrap_pyfunction!(meshtrim::deck_trim_overlaps, m)?)?;
    m.add_function(wrap_pyfunction!(meshtrim::deck_overlay_clamp, m)?)?;
    m.add_function(wrap_pyfunction!(meshtrim::deck_trim_coplanar, m)?)?;
    m.add_function(wrap_pyfunction!(meshtrim::keep_up_mask, m)?)?;
    m.add_function(wrap_pyfunction!(meshtrim::shared_points, m)?)?;
    // (and shelters' carriageway tests: shelter_intrusion, shelter_worst_post)
    m.add_function(wrap_pyfunction!(shelterfit::shelter_intrusion, m)?)?;
    m.add_function(wrap_pyfunction!(shelterfit::shelter_worst_post, m)?)?;
    m.add_function(wrap_pyfunction!(shelterfit::lines_point_min_dist, m)?)?;
    // (and busstations.centroid's shoelace centroid: ring_centroid)
    m.add_function(wrap_pyfunction!(stationgeom::ring_centroid, m)?)?;
    // 236: approach (grading.approach_add ported, with fill_z: a raised junction's arms filled to a ramp surface, not
    // offset over their own climb; junction_arm_raise, stub_carried_raise, under_deck_reach: GitHub #1043 Wesley Chapel)
    m.add_function(wrap_pyfunction!(approach::approach_add, m)?)?;
    m.add_function(wrap_pyfunction!(approach::junction_arm_raise, m)?)?;
    m.add_function(wrap_pyfunction!(approach::stub_carried_raise, m)?)?;
    m.add_function(wrap_pyfunction!(approach::under_deck_reach, m)?)?;
    // 238: gradesep_underpasses' prm[7] (a junction over a tunnel: its arms' crossings by the node count); deck_weld
    // (one height at each joint of a deck chain's per-part profile)
    m.add_function(wrap_pyfunction!(decks::deck_weld, m)?)?;
    deckfit::register(m)?;
    // 240: the road tiles' kernels (tilecuts: build_tile's cut lists as masks of the tile's roads packed once,
    // road_cut_boxes / inside_road_cuts; retaining_walls' deck_floor; offset_polyline; railways' PointMemo; doors'
    // nearest_segments), building_walls_np (Mesh's numpy blocks), segment_crossings_lists (roads._crossings)
    m.add_function(wrap_pyfunction!(tilecuts::road_cut_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::inside_road_cuts, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::road_ends_beside, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::inside_open_cuts, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::deck_floor, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::offset_polyline, m)?)?;
    m.add_class::<tilecuts::PointMemo>()?;
    m.add_function(wrap_pyfunction!(building_walls_np, m)?)?;
    m.add_function(wrap_pyfunction!(tilecuts::nearest_segments, m)?)?;
    m.add("FENCE_PROJECTION_ABI", 1)?;
    m.add_function(wrap_pyfunction!(tilecuts::fence_projection, m)?)?;
    m.add_function(wrap_pyfunction!(segment_crossings_lists, m)?)?;
    // 241: deckjoints (a deck junction of several joints one field, its lone ends pinned: junction_groups, field_pins;
    // the pads of joints a short part links merged: pad_links; GitHub #1083), gradebins' overlap yield
    m.add_function(wrap_pyfunction!(deckjoints::junction_groups, m)?)?;
    m.add_function(wrap_pyfunction!(deckjoints::field_pins, m)?)?;
    m.add_function(wrap_pyfunction!(deckjoints::pad_links, m)?)?;
    // 243: bldclear (buildings.road_clearance: footprints against the drawn carriageways, footprint_road_overlap /
    // footprint_clear: a footprint cut back to the asphalt's edge; GitHub #523 #543 #1184)
    m.add_function(wrap_pyfunction!(bldclear::footprint_road_overlap, m)?)?;
    m.add_function(wrap_pyfunction!(bldclear::footprint_clear, m)?)?;
    m.add_function(wrap_pyfunction!(bldclear::footprint_deck_clear, m)?)?;
    m.add_function(wrap_pyfunction!(bldclear::footprint_pieces, m)?)?;
    m.add_function(wrap_pyfunction!(bldclear::footprint_twins, m)?)?;
    // modelfit: a 3dmr.eu model's plan against the map's building outlines (threedmr.osm_yaw, model_footprint)
    m.add_function(wrap_pyfunction!(modelfit::model_silhouette, m)?)?;
    m.add_function(wrap_pyfunction!(modelfit::model_fit_score, m)?)?;
    m.add_function(wrap_pyfunction!(modelfit::model_fit_yaw, m)?)?;
    m.add_function(wrap_pyfunction!(modelfit::model_own_outline, m)?)?;
    m.add_function(wrap_pyfunction!(modelfit::model_cover, m)?)?;
    m.add_function(wrap_pyfunction!(modelfit::osm_join_ways, m)?)?;
    // (and roadwidth.clearance_row: the room between a street's walls its carriageway keeps clear of)
    m.add_function(wrap_pyfunction!(clearance_row, m)?)?;
    m.add_function(wrap_pyfunction!(clearance_row32, m)?)?;
        // 242: geo_world_to_latlon, chain_graph, hash01, skeleton_roof_uv, sky_walls (world gen speed)
        // 247: 242 (world gen speed) and 243 (bldclear) in one module
        // 248: tunnel networks (tunnelchain: tunnel_chain_nodes, tunnel_portal_cover; tunnel_sections_cover /
        // _buried, tunnel_cover_roads_over)
        // 253: a road joined at a bridge's end is no crossing under it whatever the C library's hypot rounds to
        // (levelrules END_EPS_M)
        // 256: tunnel_side_ground (the ground beside a tunnel read out to the walls of a trench, held where a road on
        // the ground joins it; tunnel_sections_buried's network flag)
    // 257: membudget (budget.py / memwatch.py: the settings page's Max RAM, its tiers, sizes and watchdog; 254 before)
    membudget::py::register(m)?;
    cpu_detection::register(m)?;
    cpu_split::register(m)?;
    memwatch::register(m)?;
    memrecords::register(m)?;
    placedest::register(m)?;
    preload::register(m)?;
    warmpriority::register(m)?;
    worker_sizing::register(m)?;
    m.add_function(wrap_pyfunction!(membudget::ram_auto_mb, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_limit_mb, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_tier, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_desktop_sizes, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_effective_mb, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_watch, m)?)?;
    // 637: the swapped pages at the RAM they hold (zram), a far burst's room by the system's memory under Auto
    m.add_function(wrap_pyfunction!(membudget::ram_swap_weight, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_counted_mb, m)?)?;
    m.add_function(wrap_pyfunction!(membudget::ram_burst_room_mb, m)?)?;
    runwaymarks::register(m)?;
    busbays::register(m)?;
    // 637: the map cells of arrays of points (mapcells.cells_of / cell_of)
    cellgrid::register(m)?;
    m.add_function(wrap_pyfunction!(mapcells::mapcells_xy, m)?)?;
    mapcells::register(m)?;
    m.add_function(wrap_pyfunction!(mapcells::mapcells_cell, m)?)?;
    imageryprep::register(m)?;
    photobudget::register(m)?;
        // 259: tunnel entrances (portal: portal_mesh, tunnel_cover_mesh, portal_style)
    m.add_function(wrap_pyfunction!(portal::portal_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(portal::tunnel_cover_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(portal::portal_style, m)?)?;
    portalclear::register(m)?;
    m.add("NORWAY_ROCK_ABI", 1)?;           // (portal_style_no: portals.NORWAY_ROCK_ABI)
    m.add_function(wrap_pyfunction!(portal::portal_style_no, m)?)?;
    // 261: pmtiles.rs puts a cut line's rule ranges (bridges, tunnels, levels, ...) on the line we have, by its
    // connectors (a 19 km rail line cut to 14 km had every bridge 880 m off; BNE_PMT_ANCHOR=off: as before), and reads
    // the max_height_m rule (access restrictions for vehicles over a height) (from Robitnik's PR #1193); roadz's
    // tier_crossing_runs and pixel_corridor (glki6's PRs #1171 / #1180); junctions_find's left_hand (left-hand
    // traffic's stop lines on the incoming half, zolaski333's PR #1134)
    // 263: railway stations' platform edges and link chains with their tracks / ends in grids (stationgeom:
    // station_snap_edges, station_link_chains: railstations.snap_edges / _links' chains, King's Cross / Euston tiles)
    m.add_function(wrap_pyfunction!(stationgeom::station_snap_edges, m)?)?;
    m.add_function(wrap_pyfunction!(stationgeom::station_link_chains, m)?)?;
        // 262: deterministic maths (dm: the libm crate in every kernel instead of the platform's C library; dm_vec and
        // the dm_<fn> scalars for server/dnp.py / dmath.py: Windows and Linux plan the same roads, GitHub #1169)
    dm::register(m)?;
    companion::register(m)?;
    demsample::register(m)?;
    demtiles::register(m)?;
    follow::register(m)?;
    ruralbank::register(m)?;
    followprof::register(m)?;
    raildeck::register(m)?;
    skirtuv::register(m)?;
    farlocal::register(m)?;
    farcover::register(m)?;
    terrainready::register(m)?;
    profileenable::register(m)?;
    profilemsg::register(m)?;
    profileprefs::register(m)?;
    installflow::register(m)?;
    reloadfiles::register(m)?;
    reloadpipe::register(m)?;
    provisional::register(m)?;
    prewarm::register(m)?;
    m.add_function(wrap_pyfunction!(dembias::dem_bias, m)?)?;
    regionaldem::register(m)?;
    steamruntime::register(m)?;
    m.add_function(wrap_pyfunction!(lidarbc::bc_sample, m)?)?;
    m.add_function(wrap_pyfunction!(lidarbc::bc_sparse, m)?)?;
    polardem::register(m)?;
    launchcache::register(m)?;
        // 264: 262 (deterministic maths) and 263 (stationgeom) in one module
    // 266: bldclear::footprint_twins (the same building mapped twice: one of the two outlines left out, London's
    // reports 2026-11-12); junctions_find's one-way / single-lane arms' stop lines (London reports 3, 8, 9)
    // and a rail / walkway bridge's piers kept off every road and footway under it
    // (bridgepiers: roads.pier_sites; a pier clear of the widths of the roads and the decks under its bridge)
    m.add_function(wrap_pyfunction!(bridgepiers::bridge_pier_arcs, m)?)?;
    m.add_function(wrap_pyfunction!(bridgepiers::bridge_pier_columns, m)?)?;
    m.add_function(wrap_pyfunction!(bridgepiers::deck_truss_depths, m)?)?;
    m.add("BRIDGE_SUPPORTS_ABI", bridgepiers::SUPPORTS_ABI)?;    // (the next three; bridgetypes.supports_api)
    m.add_function(wrap_pyfunction!(bridgepiers::lines_near_box, m)?)?;
    m.add_function(wrap_pyfunction!(bridgepiers::clear_of_lines, m)?)?;
    m.add_function(wrap_pyfunction!(bridgepiers::pier_obstacles, m)?)?;
    // (railpiers: rail_pier_sites; railways._sited counted only the roads the track crosses at grade)
    m.add_function(wrap_pyfunction!(railpiers::rail_pier_sites, m)?)?;
    // 267: 266 and the in-game reports' privacy scrub, log tails and upload body (reportpack: report_scrub, report_scrub_json,
    // report_log_tail, report_logs_pack, report_body, report_nearby; server/reportsend.py)
    m.add_function(wrap_pyfunction!(reportpack::report_scrub, m)?)?;
    m.add_function(wrap_pyfunction!(reportpack::report_scrub_json, m)?)?;
    m.add_function(wrap_pyfunction!(reportpack::report_log_tail, m)?)?;
    m.add_function(wrap_pyfunction!(reportpack::report_logs_pack, m)?)?;
    m.add_function(wrap_pyfunction!(reportpack::report_body, m)?)?;
    m.add_function(wrap_pyfunction!(reportpack::report_nearby, m)?)?;
    // 268: bnwt (our prebaked z14 input tiles, BNWT: the lossless tile codec, the PMTiles writer's head, a square's
    // tile-id run and a directory's entries in a range; server/bnwt.py, tools/build_bnwt.py)
    bnwt::register(m)?;
    // 273 (269-272 kept for other branches): bnwt FORMAT 2 (no cell in a tile, the cell's edges coded: open-sea tiles
    // deduplicated, run-length directory entries), bnwt_assign (a block's rows to its cells, as the parquet bbox test)
    // 274 (on 273; was 269 on its branch): the graded terrain blocks kept on disk (blockstore: blockstore_put_heights, blockstore_get_heights,
    // blockstore_put_block, blockstore_get_block, blockstore_prune; server/blockcache.py)
    m.add_function(wrap_pyfunction!(blockstore::blockstore_put_heights, m)?)?;
    m.add_function(wrap_pyfunction!(blockstore::blockstore_get_heights, m)?)?;
    m.add_function(wrap_pyfunction!(blockstore::blockstore_put_block, m)?)?;
    m.add_function(wrap_pyfunction!(blockstore::blockstore_get_block, m)?)?;
    m.add_function(wrap_pyfunction!(blockstore::blockstore_prune, m)?)?;
    blockstore::writer::register(m)?;  // BlockWriter, BLOCK_WRITER_ABI 1 (server/blockcache.py; PR #1866)
    // 275 (on 274; was 270 on its branch): a cached place's far field put back in one call (farrestore: far_restore, far_shape_stamp;
    // server/farrestore.py; 269 was left for the block chunk cache)
    retirement::register(m)?;
    m.add_function(wrap_pyfunction!(farrestore::far_restore, m)?)?;
    m.add_function(wrap_pyfunction!(farrestore::far_shape_stamp, m)?)?;
    // 276 (on 275; was 271 on its branch): the 1 m aerial packs' coverage files (aerialcov: aerial_cov_table, aerial_pack_where,
    // aerial_pack_state; server/aerialpacks.py)
    m.add_function(wrap_pyfunction!(aerialcov::aerial_cov_table, m)?)?;
    m.add_function(wrap_pyfunction!(aerialcov::aerial_pack_where, m)?)?;
    m.add_function(wrap_pyfunction!(aerialcov::aerial_pack_state, m)?)?;
    // 281: a cell's roads measured between the building walls in two calls without the interpreter lock (roadwalls:
    // road_near_cells, road_walls; roadwidth.RoadWidths.measure_many), measure_row / clearance_row's loops shared
    // with them (measure_core, clearance_core)
    // 282 (on 281): the shared decision archives (decisions: BNGD blocks of road plans and
    // cell facts, signed manifests, ed25519 checks, the npz transform; server/decisions.py, tools/build_decisions.py)
    decisions::register(m)?;
    launchconsole::register(m)?;
    decslice::register(m)?;  // (tq567: needs the module number decisions.SLICE_NATIVE names)
    experiment::register(m)?;
    // 285 (on 283; 284 is the governor branch's): the mod's textures encoded at install time from their lossless sources (texdds: texture_dds_files,
    // texture_dds, TEXDDS_ID; modtextures.py, install.py, tools/package.py)
    texdds_py::register(m)?;
    textureinstall::register(m)?;
    trafficoffsets::register(m)?;
    textureplan::register(m)?;
    trafficjbeam::register(m)?;
    texturestamp::register(m)?;
    trafficdae::register(m)?;
    installfiles::register(m)?;
    installerplan::register(m)?;
    vehicleparts::register(m)?;
    stockassets::register(m)?;
    ambientmesh::register(m)?;
    // 287 (on 285; 286 is the stage-sharing branch's, 284 the governor branch's): the per-sample kernels on threads
    // under one cap per process (par: set_native_threads, native_threads; grade_points_binned's bins, the mip levels,
    // the CPU BC1 / BC7 encoders), the far textures' DDS on the CPU (bc1fast: dds_levels' integer mips and ISPC's BC1
    // kernels; bc1_encode_fast, mip_levels_fast, bc1_ispc_linked)
    m.add_function(wrap_pyfunction!(par::set_native_threads, m)?)?;
    m.add_function(wrap_pyfunction!(par::native_threads, m)?)?;
    m.add_function(wrap_pyfunction!(bc1fast::bc1_encode_fast, m)?)?;
    m.add_function(wrap_pyfunction!(bc1fast::mip_levels_fast, m)?)?;
    m.add_function(wrap_pyfunction!(bc1fast::bc1_ispc_linked, m)?)?;
    sharehelper::register(m)?;
    // 290 (286 on its branch; 288 and 289 are other branches'): road stages shared by the server's processes (stageshare:
    // stage_claim, stage_wait, stage_release, stage_busy, stage_put, stage_get; server/plancache.py's stage_*,
    // grading._Planner._road_stage)
    stageshare::register(m)?;

    // Source and packaged launcher, add-ons, radio and graphics settings.
    addon_registry::register(m)?;
    addon_store::register(m)?;
    launchlocation::register(m)?;
    launchprofile::register(m)?;
    radio_controls::register(m)?;
    radio_directory::register(m)?;
    startsupervisor::register(m)?;
    worldgraphics::register(m)?;

    // 293 (291 and 292 are other branches'): RoadReach.grow takes the driver's intent (intent_turn, intent_brake,
    // intent_s: server/reach.py intent())
    // 295 (on 293; 294 is the stage-sharing fix branch's; written as 288 on 285, then 291 on 290): a ground photo's
    // whole paint in one call from paint lists made once per set of map cells (paintlist: PaintStyle, PaintRoads,
    // PaintPolys, PaintFields, paint_photo, pil_raster; server/paintlist.py, surface.paint_square), roadtone's coverage
    // loop shared with it
    paintlist::register(m)?;
    surfacepolygons::register(m)?;
    // 652: the ground photos' tone paint on several threads (paintpar.rs), their steps' times
    paintpar::register(m)?;
    // 296 (on 295; written as 294 on 290): the stage claims with an owner token, the process's start time and an
    // uptime lease, changed only under the folder's lock; a damaged stage file written again (stage_claim / stage_wait
    // repair; stage_put and stage_release take the token)
    // 297: domes::dome_roof (a dome over any outline from its centroid or pole of inaccessibility: Streets GL's
    // CurvedRoofBuilder, MIT; server/buildings.py _dome)
    domes::register(m)?;
    launchgpu::register(m)?;
    // 298: buildyears::oby_decode (a tile of the OSM building construction years, tools/build_osm_building_years.py,
    // server/osmyears.py: the towers' facades by era, buildings.plan)
    buildyears::register(m)?;
    // 301 (299 is the detail packs' branch, 300 a shelved branch's): buildcolours::obc_decode (a tile of the OSM
    // building and part colours, tools/build_osm_building_colours.py, server/osmcolours.py: the colours Overture drops)
    buildcolours::register(m)?;
    // 302: grow_along (grading.rail_yield_pieces' cut along the line, nearcross.rs; near_crossers' segments from a grid)
    m.add_function(wrap_pyfunction!(grow_along, m)?)?;
    // 303 (302 is the grow_along branch's): the lidar-derived road heights per map cell as a signed CDN product
    // (lidarz: lz_encode_cell / lz_decode_cell, lz_inputs_digest, lz_probe_points, lz_dem_digest; server/lidarz.py,
    // tools/build_lidarz.py) and the decision archives' file functions taking a signed product's domain (dec_*:
    // domain = "dec" | "lidarz", its own magics inside the signature)
    lidarz::register(m)?;
    // 304: the far field's per-pose kernels (the event loop's 2-7 s stalls of a BeamMP drive, 2026-11-15):
    // farsel::far_select_nodes (farfield.select, the anchor's quadtree, ported), farsel::far_horizon_radius
    // (HorizonGrid.radius), farpvs::far_pvs_tex_px (farpvs.Set.tex_px / hidden for many tiles, without the GIL);
    // far_global_select's view errors looked up in the caller's dict (not copied whole at every pose)
    farsel::register(m)?;
    farhorizon::register(m)?;
    // (304 also) far_select_nodes and far_global_select return the selection's slack (the move under which it stays the
    // same: earthd's selection gate skips only selections that could not change)
    // 305: pmt_find_many / pmt_ranges (Mapterhorn's regional elevation archives read by range reads instead of its
    // tile endpoint: server/mtarchive.py)
    m.add_function(wrap_pyfunction!(pmtiles::pmt_find_many, m)?)?;
    m.add_function(wrap_pyfunction!(pmtiles::pmt_ranges, m)?)?;
    // 306: genground::gg_fill_polys / gg_regions / gen_ground (the generated ground, BNE_GEN_GROUND: a block's 1 m base
    // colour from Sentinel-2 and the map's regions instead of a 1 m aerial photo; server/genground.py)
    farowner::register(m)?;
    genground::register(m)?;
    report_counts::register(m)?;
    host::register(m)?;
    server_flags::register(m)?;
    netblock::register(m)?;
    netfetch::register(m)?;
    netstate::register(m)?;
    netstats::register(m)?;
    // 307: gen_ground(..., gr, gc): its sampling lattices on the global texel grid, the caller's square with a halo
    // (Codex review of 306: overlapping blocks drew the same ground in other colours)
    // 308: generated ground stage 2: gg_regions(..., line, line_kind, ...) and the surface / pattern kinds,
    // gen_ground(..., poly, pdir, pphase, ...), ggshapes::gg_fill_lines / gg_poly_axes
    ggshapes::register(m)?;
    ggshade::register(m)?;
    // 309: gg_poly_axes(..., skip): linear (a histogram of the edge directions), all of a polygon's rings, clip edges left
    // out (Codex review of 308)
    // 616 (608-615 kept for other branches): PR #1412's opt-in dynamic cliffs (BNE_CLIFFS; server/cliffsettings.py
    // CLIFF_KERNEL): generation, placement, material preparation, canyon contact strips on the terrain-blended rim
    rockridge::register(m)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_edges, m)?)?;
    cliffweight::register(m)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_trial, m)?)?;
    cliffproject::register(m)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_validate, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_retreat, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_ground, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_clearance, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_reduce, m)?)?;
    m.add_function(wrap_pyfunction!(cliffdetail::cliff_detail_subdivide, m)?)?;
    rockgrid::register(m)?;
    m.add_function(wrap_pyfunction!(cliffdetail::cliff_detail_weights, m)?)?;
    m.add_function(wrap_pyfunction!(cliffdetail::cliff_detail_displace, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_height_sample, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_terrain_envelope, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_cut_chart, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_refine_grid, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_grid_normals, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_mesh_layout, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_surface_uv, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_mesh_finish, m)?)?;
    cliffjoin::register(m)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_mesh_clip, m)?)?;
    m.add_function(wrap_pyfunction!(cliffcuts::cliff_cut_toes, m)?)?;
    gameinstall::register(m)?;
    trafficarrays::register(m)?;
    jobrequest::register(m)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_output, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_restore, m)?)?;
    m.add_function(wrap_pyfunction!(clifflod::cliff_lod_clusters, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstream::cliff_stream_parts, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_strip_project, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_strip_domains, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_contact_runs, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_contact_order, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_contact_patches, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_contact_map, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstream::cliff_contact_batches, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_terrain_sample, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_terrain_faces, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_strip_tint, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstrips::cliff_strip_mesh, m)?)?;
    rockbands::register(m)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_surface, m)?)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_attributes, m)?)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_relief_weights, m)?)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_normals, m)?)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_fill_gaps, m)?)?;
    m.add_function(wrap_pyfunction!(clifftransition::cliff_transition_clip, m)?)?;
    m.add_function(wrap_pyfunction!(cliffselect::cliff_select, m)?)?;
    m.add_function(wrap_pyfunction!(cliffappearance::cliff_families, m)?)?;
    m.add_function(wrap_pyfunction!(cliffappearance::cliff_rock_tints, m)?)?;
    clifftone::register(m)?;
    m.add_function(wrap_pyfunction!(cliffappearance::cliff_color_transfer, m)?)?;
    m.add_function(wrap_pyfunction!(cliffappearance::cliff_material_tints, m)?)?;
    wallfield::register(m)?;
    m.add_function(wrap_pyfunction!(cliffphoto::cliff_photo_queries, m)?)?;
    m.add_function(wrap_pyfunction!(cliffphoto::cliff_photo_tints, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_base_seeds, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_base_cells, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_sample_surface, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_footprint_queries, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_rough_faces, m)?)?;
    rockuv::register(m)?;
    m.add_function(wrap_pyfunction!(cliffstock::cliff_contact_maps, m)?)?;
    m.add_function(wrap_pyfunction!(cliffstock::cliff_contact_color_factor, m)?)?;
    m.add_function(wrap_pyfunction!(cliffground::cliff_ground_maps, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_outcrop_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_surface_normals, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_seat_companions, m)?)?;
    rockmask::register(m)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_layout, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_boundaries, m)?)?;
    m.add("FACE_AXIS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_labels, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_sample_colors, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_detail_row, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_photo_field, m)?)?;
    m.add_function(wrap_pyfunction!(clifffar::cliff_far_projection_axes, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_owned, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_allowed_cells, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_companion_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_outcrop_poses, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_rubble_poses, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_rubble_selection, m)?)?;
    m.add_function(wrap_pyfunction!(cliffplacement::cliff_rubble_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(cliffselect::cliff_components, m)?)?;
    m.add_function(wrap_pyfunction!(cliffselect::cliff_grow, m)?)?;
    m.add_function(wrap_pyfunction!(cliffselect::cliff_extend, m)?)?;
    m.add_function(wrap_pyfunction!(cliffsurface::cliff_surface, m)?)?;
    m.add_function(wrap_pyfunction!(cliffcuts::cliff_cut_select, m)?)?;
    m.add_function(wrap_pyfunction!(cliffcuts::cliff_road_clearance, m)?)?;
    m.add_function(wrap_pyfunction!(cliffcuts::cliff_cut_ends, m)?)?;
    m.add_function(wrap_pyfunction!(cliffcuts::cliff_cut_sustained, m)?)?;
    // 310: stage 3 perf: gg_grid (the texel grid and its Web-Mercator metres, rectangles), the edge-table polygon fill,
    // the capsule-interval line fill, value_noises on the kernels' threads (all the same output)
    // 311: stage 3 steps 2-3: gg_regions(..., t) with the bounded hedgerow skirt; gen_ground's field-edge barriers and
    // forest floor
    // 312: stage 3 steps 4-5: unmapped crop's furrows where the photo shows periodic strips (a structure tensor on the 8 m
    // cells, 32 integer normals, a lag test), the surfaces' palette by the support of their photo colour
    // 320: veg_clumps(..., segs, hws, grid, merc_per_m, rad, max_shift_m) -> (..., stats): the far clumps kept off the
    // carriageways (split at a road, moved off it, else their trees single). (313-319 left for the parallel ground
    // work's bumps)
    // 321: veg_clumps(..., own, blocked): a clump moved off a road stays in its map cell and off buildings / water
    // (Codex review of 320)
    // 313: stage 4: gg_discs (where the game's trees stand), gg_regions(..., floor, skirt), gen_ground(..., floor,
    // floor_mode): the forest floor follows the placed trees
    // 314: stage 5: ggshade (gg_sun_fit, gg_relight: the capture sun's shadows out of the Sentinel-2 colour);
    // gen_ground's LOST texels, its crowns' shading from no direction
    // 322: both of the above merged (321 vegetation clumps + 313/314 generated ground stages 4-5)
    // 370: genground::gen_ground_pair(..., floor_mode, gaps) (the ground and its canopy version in one pass: the far
    // rings' and the block's forest floor fade through the mips, byte for byte two gen_ground calls; gaps: the block's
    // unplaced gaps in the photo's colour in the canopy version too)
    // the Rust port's phase 1 (the game connection in Rust), first numbered 360-362 on its branch:
    // 360: the game connection in Rust (the Rust port's phase 1, plan section 4): Host / Wire / HostBatch, host_hold_gil
    // (protocol.HostServer / HostStream)
    // 361: the host wakes the loop through a local socket pair (Host.take_wake / take; no GIL in the hand-over, the
    // HostBatch class gone), Host(..., merge, record, record_out): the pose merge (1b) and the recorder (1c),
    // host_read_recording
    // 362: Wire.consumed / unread: the read side's flow control (asyncio's StreamReader: reading stops past 128 KiB the
    // handler has not consumed, goes on at 64 KiB; Codex review of 28c35fc0), poses merged as they come
    // 371: phase 1 merged onto 370 (the host as 362 had it)
    m.add_function(wrap_pyfunction!(crossingkits::crossing_posts, m)?)?;
    m.add_function(wrap_pyfunction!(railxing::corridor_ground, m)?)?;
    // 372: railxing::corridor_ground (railxing.corridor_ground, BNE_RAIL_XING: a grid over the tracks' points, not
    // numpy's distance matrix per pair of lines; the same bits)
    // 373: deck_trim_overlaps(..., params[4] = TRIM_ALONG_COS): only another deck running along a deck trims it, not
    // one crossing it (a hole across the B 254's deck over a track's at Trutzhain; PR #1397, first numbered 310)
    // 374: membudget's map data clamp 160-384 MB (384 at the 24 GB cap; PR #1325)
    // 376 (first numbered 374): RoadRules.width_rejects (roads.width_repair: a mapped width wider than its lanes'
    // platform is a right-of-way, not the carriageway; the road revamp's WIDTH repair, MA Route 2 GitHub #901)
    // 377 (first numbered 375): grade_points: a road holds its carriageway whole only over no approach of its rank
    // leading onto a bridge (gradebins Pt.arank: the Stonehouse Bridge's deck end stepped 1.6 m into the gyratory it
    // runs into, GitHub #1374)
    m.add_function(wrap_pyfunction!(roadnet::copies::joint_desc, m)?)?;
    roadlayout::register(m)?;
    // 378: the road revamp's R2a (roadnet: the spec inputs' Python glue ported byte for byte): roadnet::copies::joint_desc
    // (roads.joint_desc: each joint from the copy in its own cell, keys by Python's round(x, 6))
    m.add_function(wrap_pyfunction!(roadnet::columns::cycle_streets, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::columns::rule_cols, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::columns::osm_values, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::columns::layer_lengths, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::columns::spec_columns, m)?)?;
    // 379: R2a's spec input columns (roadnet::columns: cycle_streets, rule_cols, osm_values, layer_lengths,
    // spec_columns: roads._spec_inputs' class codes, eligibility, rings, smoothness, name codes, sidewalks, connectors)
    m.add_function(wrap_pyfunction!(roadnet::cachecols::road_cache_items, m)?)?;
    roadlayer::register(m)?;
    m.add_function(wrap_pyfunction!(roadnet::columns::rule_row_index, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::levelkinds::range_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::levelkinds::range_todo, m)?)?;
    m.add_class::<roadnet::surfaces::SurfaceRules>()?;
    m.add_function(wrap_pyfunction!(roadnet::surfaces::regional_unpaved, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::surfaces::regional_tagged_share, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::nopass::no_passing, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::surfaces::map_surface_values, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::surfaces::aisles, m)?)?;
    // 380: R2a's surfaces (roadnet::surfaces: SurfaceRules.token / kind / spec_surfaces / sweden_surfaces,
    // map_surface_values, aisles: roads.surface_token, surface_kind, _map_surface_values, _spec_inputs' surface columns)
    m.add_function(wrap_pyfunction!(roadnet::assembly::specs_of, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::assembly::dual_cols, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::assembly::dual_apply, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::assembly::ground_med_dir, m)?)?;
    // 381: R2a's spec assembly (roadnet::assembly: specs_of, dual_cols, dual_apply, ground_med_dir: roads._specs_of,
    // dual_carriageways' columns and result, _bridge_specs' ground columns)
    m.add_function(wrap_pyfunction!(roadnet::laneflow::lane_flow_rows, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::laneflow::lane_flow_lists, m)?)?;
    // 382: R2a's lane flow rows (roadnet::laneflow: lane_flow_rows, lane_flow_lists: roads._lane_flow_rows with
    // _ramp_candidates, _lane_flow_local's lists)
    m.add_function(wrap_pyfunction!(roadnet::lanesplit::lane_joint_specs, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::lanesplit::lane_split_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::lanesplit::lane_ease, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::lanesplit::lane_offset, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::lanesplit::lane_tag_parts, m)?)?;
    // 383: R2a's lane sections (roadnet::lanesplit: lane_joint_specs, lane_split_jobs, lane_ease, lane_offset:
    // lanesections.split's plan, _joint_specs, _ease, _offset; lane_tag_parts: roads.lane_tag_parts)
    m.add_function(wrap_pyfunction!(racedig::race_dig_floor, m)?)?;
    // 384: racedig::race_dig_floor (racedig.py, BNE_RACEWAY_DIG: a tunnel part dug under a racetrack, the track's
    // surface kept; road revamp R1k)
    m.add_function(wrap_pyfunction!(roadnet::regions::outline_contains, m)?)?;
    m.add_class::<roadnet::regions::PolygonIndex>()?;
    // 385: R2a's region tests (roadnet::regions: outline_contains = sweden.contains, PolygonIndex.lookup =
    // signstates.states' polygon test)
    m.add_function(wrap_pyfunction!(roadnet::rings::ring_radius, m)?)?;
    // 386: R2a's roundabout ring radius (roadnet::rings::ring_radius = roads.ring_radius: dnp.lstsq's QR and eigh
    // answers, numpy's sums in their orders)
    m.add_function(wrap_pyfunction!(roadnet::regions::width_regions, m)?)?;
    // 387: R2a's width regions (roadnet::regions::width_regions = roads._width_regions: the US by the states' test, Japan
    // by its box at each road's middle point)
    // 390: roadgeom::curve_deck_radii, deck_crest_radii (roads.py BNE_DECK_K_SPEED: deck vertical curves by the
    // road's design speed; road revamp R1e)
    m.add_function(wrap_pyfunction!(roadnet::countries::europe_countries, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::countries::europe_road_countries, m)?)?;
    // 391: R2a's European street country (roadnet::countries = europewalks.country_for: the territories' box, the
    // border bands, europeinfra.COUNTRIES; for points and for each road's middle point)
    m.add_function(wrap_pyfunction!(roadnet::verdicts::roadsurf_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::verdicts::roadsurf_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::verdicts::photo_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::verdicts::photo_values, m)?)?;
    // 392: R2a's photo surface inputs (roadnet::verdicts: roadsurf.candidates and layer_verdicts' store lookup,
    // photosurface.verdicts' selection, _spec_inputs' fill of the photo's values)
    m.add_function(wrap_pyfunction!(roadnet::flowhome::lane_flow_home, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::flowhome::lane_overrides, m)?)?;
    // 400: R2a's lane flow from the home cells (roadnet::flowhome: roads._lane_flow_home's neighbour / home-cell
    // remap, _lane_overrides' making)
    m.add_function(wrap_pyfunction!(roadnet::eustreets::eu_street_pass, m)?)?;
    // 401: R2a's European street pass (roadnet::eustreets = _road_specs' europewalks pass: the filter, middle point,
    // mapped width and frontage; europewalks.plan and country_for as callbacks)
    m.add_function(wrap_pyfunction!(roadnet::levelkinds::level_kind_mask, m)?)?;
    // 402: R2a's level kinds (roadnet::levelkinds::level_kind_mask = _bridge_specs' "has a range of that kind" loop)
    m.add_function(wrap_pyfunction!(roadnet::splitlayer::lane_split_layer, m)?)?;
    // 403: R2a's lane section layer (roadnet::splitlayer::lane_split_layer = lanesections.split's new-layer assembly:
    // the columns gathered, the sections' values, LANE_MAX, the geometry and rule rows, the cut points' connectors)
    m.add_function(wrap_pyfunction!(roadnet::widthlanes::lane_evidence, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::widthlanes::width_rejected, m)?)?;
    // 404: R2a's lane evidence and width repair (roadnet::widthlanes: roads._lane_evidence's loop, width_rejected's
    // body: the class codes, the candidates, the home copies' lanes, the trunk / one-way tests)
    m.add_function(wrap_pyfunction!(racejoin::raceway_ground, m)?)?;
    m.add_function(wrap_pyfunction!(racejoin::raceway_dominance, m)?)?;
    m.add_function(wrap_pyfunction!(racejoin::raceway_join_reach, m)?)?;
    // 405 (404 taken by another branch the same day): racejoin (grading.raceway_ground in Rust, bit for bit, and its
    // layered rule for BNE_RACEWAY_DIG: a raceway ending on another gives way to it, raceway_dominance)
    // 440: racejoin's joins with their reach (5-tuples), raceway_join_reach, through lines at a node; race_dig_floor's
    // round_up_at (the coordinator's range 440-449 for this branch)
    m.add_function(wrap_pyfunction!(laneclear::lane_posts, m)?)?;
    m.add_function(wrap_pyfunction!(laneclear::corner_posts, m)?)?;
    m.add_function(wrap_pyfunction!(laneclear::tunnel_street_runs, m)?)?;
    m.add_function(wrap_pyfunction!(laneclear::lane_barriers, m)?)?;
    m.add_function(wrap_pyfunction!(propassembly::assembly_cull, m)?)?;
    m.add_function(wrap_pyfunction!(propassembly::wire_cull, m)?)?;
    m.add_function(wrap_pyfunction!(propassembly::wire_assembly_cull, m)?)?;
    // 430: street furniture assemblies culled as one (propassembly; racedig.clear_props, under_decks)
    // 431: Codex's review of 1bc9f8cb: assembly_cull (any structural member culls the assembly, lenses follow;
    // replaces prop_assemblies / assembly_drop), wire_cull (a span goes with its end supports culled in this tile or
    // the next; replaces wire_ends_at_supports); power_line_layout takes the yards' rings and the gantries' offset (a
    // line end moved with its gantries inside the fence)
    // 432: Codex round 2: power_line_layout returns each wire's supports and the ground under each end's gantries
    // (ends (e, 6)), takes the kit's gantries / anchor and a ground callback, and drops an end whose gantries fit
    // nowhere; substation_yard returns a z column (an anchored gantry's ground)
    // 433: power_line_layout merges a line end only into an earlier end of the same yard whose gantries stand
    // 434: power_line_layout takes each yard ring's yard id: a line end moves and merges within its own yard only
    // 435: power_line_layout's ends carry their yard's id (e, 7): each anchored in its own yard only
    // 436: power_line_layout's wire supports give a line end's gantry row (kind 2: its place, ground, yaw)
    // 437: power_line_layout keeps the vertices either side of a yard's edge (start-independent line ends)
    // 438: BNE_POWER_YARDS: power_line_layout keeps yard-edge vertices only with yards given; a gantry fits with
    // its whole footprint; substation_yard clips an anchored kit only with anchors (a, 5)
    // 439: a gantry's footprint has no yard ring vertex under it (a hole inside it)
    m.add_function(wrap_pyfunction!(railfit::rail_crossing_runs, m)?)?;
    m.add_function(wrap_pyfunction!(railfit::rail_road_ends, m)?)?;
    m.add_function(wrap_pyfunction!(railfit::station_platform_trim, m)?)?;
    m.add_function(wrap_pyfunction!(railseam::rail_seam_couple_ground, m)?)?;
    m.add_function(wrap_pyfunction!(railseam::rail_seam_couple_decks, m)?)?;
    // 420: railfit (BNE_RAIL_ROAD_FIT, the reports r63 / r64 / r92): rail_crossing_runs = railways.crossing_records (the
    // 3D track's cut and the crossing deck from one record), rail_road_ends = dead_ends' road test, station_platform_trim =
    // railstations._off_roads; railseam::rail_seam_couple_ground = grading.seam_on_ground (BNE_RAIL_SEAM_NATURAL, r61 / r62 / r80)
    // 421: rail_crossing_runs, rail_road_ends (z_end, rail heads, cos, dz) and railseam::rail_seam_couple_ground (rown)
    // as they are now; 420's rail_run_ends, rail_deck_line and rail_seam_natural gone (Python and module ship together)
    // 422: rail_crossing_runs takes rail_out (the outer rail kept off a shallow crossing's lane); 423: rail_road_ends
    // takes the parts' gauges and reads their ends only
    // 470: dirtnoise::DirtNoise (grading.dirt_bumps / dirt_bank's random numbers: integer splitmix64, Irwin-Hall
    // normals, multiplication-method Poisson; numpy's Generator called the platform libm)
    m.add_function(wrap_pyfunction!(roadnet::specjson::specs_json, m)?)?;
    m.add_function(wrap_pyfunction!(roadnet::specjson::specs_from_json, m)?)?;
    // 450: R2a's spec storage (roadnet::specjson: roads._spec_json and spec_from_json / _specs_from, the cell facts'
    // "specs" and the plans' openings; the coordinator's range 450-459 for road-r2a5)
    m.add_class::<roadnet::countries::CountryLookup>()?;
    // 451: R2a's scalar country lookup (roadnet::countries::CountryLookup: europewalks.country_for made once, its
    // territories' set kept)
    m.add_function(wrap_pyfunction!(onewayjoin::oneway_join_ends, m)?)?;
    // 452: the full port's oneway_joins.apply (onewayjoin::oneway_join_ends: one-way ends moved to the two-way's lane)
    osmtile::register(m)?;
    m.add_function(wrap_pyfunction!(osmrows::osm_rows, m)?)?;
    m.add_function(wrap_pyfunction!(osmrows::osm_tags, m)?)?;
    // 453: the full port's OpenStreetMap tag rows (osmrows: osmtags._rows, tags_and_ways' tag dicts)
    m.add_function(wrap_pyfunction!(textcol::text_column, m)?)?;
    // 454: the full port's mapgeom.text_column (textcol: the decode's text attributes as one "<U" array)
    m.add_function(wrap_pyfunction!(osmjoin::osm_join, m)?)?;
    m.add_function(wrap_pyfunction!(osmjoin::osm_own_way_lanes, m)?)?;
    m.add("WIDTH_REJECTED_ABI", 2)?;        // (width_rejected's ramps: one-way links tested too)
    m.add("UNDERPASS_ABI", 2)?;             // (underpass_offsets' 8th setting, hold and pins: roads through a lowered junction)
    m.add("OSM_WAY_LANES_ABI", 1)?;         // (osm_own_way_lanes' interface; osmtags.join checks it)
    // 455: the full port's osmtags.join columns (osmjoin: way ids, the same-named ways, the float and text columns,
    // the lanes of the same-named way going the same way; roadlanes.join stays Python)
    m.add_function(wrap_pyfunction!(lanesjoin::lane_count, m)?)?;
    m.add_function(wrap_pyfunction!(lanesjoin::lanes_need, m)?)?;
    m.add_function(wrap_pyfunction!(lanesjoin::lanes_join, m)?)?;
    // 456: the full port's roadlanes.count and roadlanes.join (lanesjoin: the OSM counts, the highway boxes asked of
    // the geometry, the geometry match through dm::interp)
    m.add_function(wrap_pyfunction!(dmmatmul::dm_matmul, m)?)?;
    // 472: the full port's dnp.matmul / dnp.dot (dmmatmul: numpy's matmul rules, the products summed in the Python's
    // order, numpy's floating-point errors reported as np.errstate says)
    m.add_function(wrap_pyfunction!(structures::groups::structure_groups, m)?)?;
    // 480: road revamp RS step S1 (structures::groups::structure_groups: which decks of one bridge chain form one
    // structure; roads writes them as a shadow JSON per chain, BNE_DECK_STRUCT=shadow). 472-479 left to other branches
    m.add_function(wrap_pyfunction!(structures::groups::structure_touch, m)?)?;
    // 481: RS step S2a: structure_groups takes an outside flag per member (its own kind kept: an outside conflict only
    // where the pair could be one structure) and returns each member's duplicate (one way under two part keys);
    // structure_touch, the pairs the chain closure must hold (BridgeProfiles._resolve on the switch path)
    m.add_function(wrap_pyfunction!(railbeds::rail_bed_heights, m)?)?;
    // 483: the full port's railways._avg / bed_heights (railbeds::rail_bed_heights: every ground part of one
    // railways.profile in one call, numpy's cumsum order). (r2a7 was given 473-479, but dev's module is 480 already
    // (rs-s1): VERSION has to pass 480 so that a 480 module, which lacks it, fails the start check)
    m.add_function(wrap_pyfunction!(raildrawn::rail_drawn_cols, m)?)?;
    // 486: the full port's railways.drawn / wear (raildrawn::rail_drawn_cols: a layer's drawn class and wear per
    // feature in one pass, the glue reading the columns). 484 and 485 are other branches'
    m.add_function(wrap_pyfunction!(railspans::rail_span_clip, m)?)?;
    m.add_function(wrap_pyfunction!(railspans::rail_underpass_hits, m)?)?;
    m.add_function(wrap_pyfunction!(railspans::rail_underpass_distance, m)?)?;
    m.add_function(wrap_pyfunction!(railspans::rail_bridge_ends, m)?)?;
    featurebounds::register(m)?;
    // 487: the full port's railways._span_underpasses / _clip / _underpass_masks / _underpass_distance (railspans: a
    // node window's parts over the road tunnels and cut to the window in one call)
    m.add_function(wrap_pyfunction!(structures::heights::structure_heights, m)?)?;
    // 488: road revamp RS step S2b part 1 (structures::heights::structure_heights: one joint height solve per
    // structure, BNE_DECK_STRUCT=shadow's JSON alone; given 485-489, past 487 so that a 487 module fails the start check)
    buildingfilter::register(m)?;
    m.add_function(wrap_pyfunction!(osmml::osm_over_ml, m)?)?;
    // 489: OpenStreetMap over machine-learned building outlines (osmml::osm_over_ml: an ML outline where OSM maps a
    // cell's buildings, or overlapping an OSM one, left out; the user, 2026-11-18). 488 is another branch's
    m.add_class::<railindex::RailIndex>()?;
    m.add_function(wrap_pyfunction!(railindex::rail_parts_select, m)?)?;
    m.add_class::<railunder::UnderpassIndex>()?;
    signpavement::register(m)?;
    shellbottom::register(m)?;
    parkclear::register(m)?;
    vegseat::register(m)?;
    m.add_class::<railunder::UnderpassSeen>()?;
    m.add_function(wrap_pyfunction!(railunder::rail_underpass_select, m)?)?;
    // 491: the full port's railways.parts feature loop (railindex: a layer's rail features per frame in a RailIndex,
    // a window's selection, pieces, clip test, resampling and sort in one call) and railways.road_underpasses
    // (railunder: a layer's roads with a tunnel in an UnderpassIndex, a window's short tunnels in one call). 488-490
    // are other branches'
    m.add_class::<railnode::RailNode>()?;
    m.add_function(wrap_pyfunction!(railnode::rail_node_pack, m)?)?;
    // 492: the full port's railprofile._make_node packing (railnode: a lattice node's beds by (fid, kind) and
    // centimetre key in a RailNode, the last of equal keys; RailNode.find, railprofile._find's lookup)
    m.add_function(wrap_pyfunction!(stationzone::station_zone, m)?)?;
    // 494: the full port's busstationmesh.zone loops and _clip_cell (stationzone::station_zone: a station's walkable
    // ground, kerb walls and tactile strips from walk_field's lattice in one call)
    seapolygons::register(m)?;
    m.add_function(wrap_pyfunction!(seawater::sea_cell_lookup, m)?)?;
    // 495: the full port's seacarve.SeaCarver.water cell lookup (seawater::sea_cell_lookup: the bilinear floor depth,
    // the nearest pixel's level and the near-sea test straight from a cell's block-stored raster)
    // 496: power_line_layout takes span_ground and span_clear (the spans' clearance over the ground: towers (t, 5) with
    // their scale, supports (k, 12)); skeleton_roof fails a skeleton with a node over its distance to the outline (an
    // 18 km gabled roof, report W545TFKJ); street_points finds a spot clear of every carriageway (report 5T7V9FNQ).
    // 500: enu_rings and enu_bounds (mapgeom.enu_rings / enu_bounds: many rings' frame conversion in one call, the
    // per-ring enu_xy calls of railways.crossings, ChainView._todo and the like)
    wearplan::register(m)?;
    m.add_function(wrap_pyfunction!(roadwear::surface_plan, m)?)?;
    m.add_function(wrap_pyfunction!(roadwear::puddle_plan, m)?)?;
    m.add_function(wrap_pyfunction!(roadwear::puddle_atlas_px, m)?)?;
    m.add_function(wrap_pyfunction!(roadwear::puddle_spots, m)?)?;
    // 499: road revamp v2 P1c (BNE_SURFACE_V2): roadwear::surface_plan (surface variation, tyre wear on the lane
    // centres, repair patch strips along a tile's roads) and follow_tris's `clear` (a whole overlay triangle raised
    // where the ground bulges inside it: no dip under its lift). 495-498 are other branches'
    m.add_function(wrap_pyfunction!(sidewalks::v2::sidewalk_mesh2, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::v2::sidewalk_probes, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::v2::sidewalk_reveal, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::v2::walk_crossings, m)?)?;
    // 502: sidewalks v2 (server sidewalks.V2, the road revamp's P1d): sidewalk_mesh2 (per-vertex reveal, rolled kerbs,
    // driveway ramps, corner slabs at their absolute top, backs on the ground), sidewalk_probes / sidewalk_reveal (the
    // walk's own smoothed profile), walk_crossings (where driveways cross a walk); junctions_find takes a 24th constant,
    // the curb returns' arc step. 497-501 are other branches'
    m.add_function(wrap_pyfunction!(batter_probes, m)?)?;
    m.add_function(wrap_pyfunction!(batter_params, m)?)?;
    m.add_function(wrap_pyfunction!(batter_apply, m)?)?;
    m.add_function(wrap_pyfunction!(walls_rays, m)?)?;
    m.add_function(wrap_pyfunction!(walls_rays32, m)?)?;
    // 497: vanilla-style cut and fill slopes (batter: batter_probes, batter_params, batter_apply, and walls_rays /
    // walls_rays32 for the buildings beside them; grading BNE_BATTER, road revamp v2 P1a). 495 and 496 are other
    // branches'
    m.add_function(wrap_pyfunction!(batter_apply_vw, m)?)?;
    m.add_function(wrap_pyfunction!(batter::batter_window, m)?)?;
    m.add_function(wrap_pyfunction!(batter_combine, m)?)?;
    // 503: batter_apply_vw, batter_combine (the vanilla slopes' heights and today's weight apart: today's grading made
    // only where its weight is not 0; each bin's segments met nearest first, so a point in a core stops within its
    // first pairs).
    // 498-502 are other branches'
    // 504: sub_polyline / sub_polylines (subpoly.rs: roads.sub_polyline, a feature's rings x level ranges in one call
    // for _parts_by_level_new, _part_keys_new, railways._pieces_of, height_limit_lines). 502-503 are other branches'
    // where the ground bulges inside it: no dip under its lift)
    m.add_function(wrap_pyfunction!(structures::abutments::structure_abutments, m)?)?;
    // 493: road revamp RS step S2b part 2a (structures::abutments::structure_abutments: one abutment height per
    // structure end, grading's plans on BNE_DECK_STRUCT=abut)
    m.add_function(wrap_pyfunction!(roadshape::decks::deck_shape, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::decks::deck_simple, m)?)?;
    // 498: road revamp v2 phase P1b (roadshape::decks: deck_shape, a simple structure's deck line from the road's
    // smooth line with its skewed end lines and buried ends; deck_simple, which structure groups are simple;
    // BNE_ROADSHAPE=decks)
    // 505: try598's 501 (P1c, the Rust ports 494-500) with RS S2b part 2a (493) and v2 P1b (498) merged; 502-504 are
    // other branches'
    // 508: the full Rust port's r2a18 (sidewalks::sidewalk_normals, sidewalks._normals_2d); 506-507 are other branches'
    m.add_function(wrap_pyfunction!(roadshape::forks::fork_records, m)?)?;
    // 510: road revamp v2 phase P2a (roadshape::forks::fork_records: the fork / gore records from the map, shadow only,
    // BNE_ROADSHAPE=sheet); 509 is another branch's
    // 511: v2 P1c trim (follow_tris refine)
    // 512: try598 with both 510 (P2a) and 511 (P1c trim) merged
    // 513: v2 P2a2 (fork_records: noses from the lanes + a fitted gore width, the separation held; at-grade slip lanes
    // flagged, no record; three more params)
    m.add_function(wrap_pyfunction!(roadshape::sheet::deck_sheets, m)?)?;
    m.add_class::<roadshape::segments::SegmentCell>()?;
    m.add_class::<roadshape::segments::SegmentWindow>()?;
    m.add_function(wrap_pyfunction!(roadshape::segments::connector_vertices, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::paint::pavement_coverage, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::lanes::lane_cell_rows, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::lanes::lane_tag_columns, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::lanes::lane_connectors, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::lanes::lane_graph, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::profile::surface_road_floors, m)?)?;
    m.add_function(wrap_pyfunction!(railindex::surface_rail_samples, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::grade::surface_grade_sections, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::lane_surface, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::ringends::ring_ends, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_slab_solid, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_slab_rows, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_ramp_offsets, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_surface_groups, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_surface_z, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_event_rows, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::deck::deck_surface_edges, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::surface::cut_lines, m)?)?;
    // 542: road surface v3 phase S2 (roadshape::surface: the ground road surface as one mesh, lane strips sharing
    // their rows, pieces welded to the roads on shared rows, markings from the boundaries; BNE_ROADSURF_V3=surface)
    // 538: road surface v3 phase S1 (roadshape::lanes::lane_graph: strokes, anchored ordered lane boundaries, gore
    // from geometry, the TaperRule table; BNE_ROADSURF_V3=shadow, nothing built reads it)
    // 514: v2 P2b (roadshape::sheet::deck_sheets: exits off bridges as one deck, BNE_ROADSHAPE=sheet)
    // 515: v2 P2c (deck_sheets: the union ends where the heights part when the edges' split fails the height tests)
    m.add_function(wrap_pyfunction!(roadshape::profile::profile_members, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::profile::profile_solve, m)?)?;
    m.add_function(wrap_pyfunction!(roadshape::pins::profile_pin_field, m)?)?;
    m.add("PIN_FLAT", 1)?;           // profile_pin_field takes qflat
    m.add("PIN_HOLD", 1)?;           // and qhold
    // 516: v2 P3a (roadshape::profile: the stretches from anchor to anchor through a chain's decks and their joint
    // height solve, shadow only, BNE_ROADSHAPE=profile)
    // 521: v2 P3b (roadshape::pins::profile_pin_field: the joint profile's approach ground into the graded ground)
    worldprops::register(m)?;
    bldmesh::register(m)?;
    powerplants::register(m)?;
    // 519: the full Rust port's r2a19 (bldmesh: buildings.Mesh as BldMesh, the box-frame roofs, lids, cornices, boxes,
    // stoops, signs and roof-clutter boxes of buildings.build); 516-518 are other branches'
    // 524: try598 with 521 (P3b) and 519 (r2a19) merged; 522-523 are other branches'
    m.add_function(wrap_pyfunction!(deckreach::deck_stations, m)?)?;
    m.add_function(wrap_pyfunction!(deckreach::deck_reach, m)?)?;
    // 518: deckreach::deck_reach (a slab's reach along each deck part's whole line, at fixed stations: the tiles either
    // side of a seam agree on it), on 516 (P3a); 517 is another branch's
    // 526: try598 with 524 and 518 (deckreach) merged; 525 is another branch's
    // 523: v2 P3c (profile_pin_field: each approach's pin weight local to its own line and abutment)
    // 529: try598 with 526 and 523 (P3c) merged; 525, 527, 528 are other branches'
    m.add_function(wrap_pyfunction!(railprof::rail_profile, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_over_roads, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_deck_room, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_deck_rooms, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_lowest_limits, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_tunnel_bed, m)?)?;
    m.add_function(wrap_pyfunction!(railprof::rail_approach_rays, m)?)?;
    // 525: the full port's railways.profile (railprof: the beds, the decks' approach levels, the underpasses'
    // clearance and the decks run out along the track in one call; the ground stays the caller's)
    // 530: try598 with 529 and 525 (r2a20) merged; 527-528 are other branches'
    // 522: revampfix (batter::apply_vw: a corridor loosened behind an end its plan does not carry it on past, cap_loosen)
    // 531: revampfix2 (522 on try598; batter_apply_vw's continuation links from plan_pack's nb); 530 is another branch's
    // 532: try598 with 530 and 531 (revampfix2) merged
    // 528: the full Rust port's phase 2a (host/pyjson.rs: protocol.encode's bytes; host/pyjob.rs: PyJobs; host/msgs.rs:
    // far_tile, far_swap, far_remove, far_done, status and load_progress made in Rust); 527 is another branch's
    // 533: try598 (532) with 528 (port2a) merged: the version the protocol layer asks for (532 lacks it)
    // 534: v2 P3d on try598 (533): profile_solve's twins, junction nodes, cross-level sheet ends, approaches under
    // decks; deck_trim_overlaps' coplanar mode
    // 535: the full Rust port's phase 2b on try598 (534): host/farstate.rs, the far state machine (FarState;
    // far_swap_groups)
    // 537: try598 with 536 (P3e) and 535 (port2b) merged
    // 545: bus station feature extraction, layout, render and collision meshes (Codex GPT-6.2-Astra port).
    busstation::register(m)?;
    busground::register(m)?;
    randomplace::register(m)?;
    startplace::register(m)?;
    // 548: try598 with 547 and 545 (busstation) merged
    m.add_function(wrap_pyfunction!(railcrossings::rail_crossing_roads, m)?)?;
    m.add_function(wrap_pyfunction!(railcrossings::rail_cut_worn, m)?)?;
    // 550: ground-road surface partitions, lane window selection and pavement coverage.
    // 552: try598 with 549 (codex-port2 rail crossings) and 550 (v3 S2b) merged
    // 556: merged
    // 558: merged
    // 559: merged
    m.add_function(wrap_pyfunction!(townwalk::sidewalk_join_run, m)?)?;
    m.add_class::<townwalk::TownFrontage>()?;
    m.add_function(wrap_pyfunction!(townwalk::town_marks, m)?)?;
    m.add_function(wrap_pyfunction!(townwalk::town_brick, m)?)?;
    m.add_function(wrap_pyfunction!(townwalk::town_slab, m)?)?;
    m.add_function(wrap_pyfunction!(frontage::town::town_paving, m)?)?;
    m.add_function(wrap_pyfunction!(frontrefine::frontage_refine, m)?)?;
    m.add_function(wrap_pyfunction!(linethin::line_thin, m)?)?;
    m.add_function(wrap_pyfunction!(linethin::line_thin_xy, m)?)?;
    m.add_function(wrap_pyfunction!(linethin::seg_dists, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::town::town_area_mesh, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::town::town_weld, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::town::town_outline, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::town::town_fit, m)?)?;
    m.add_function(wrap_pyfunction!(sidewalks::town::town_conform, m)?)?;
    // 561: merged
    // 562: merged
    // 563: merged
    m.add_function(wrap_pyfunction!(terrainblock::block_coordinates, m)?)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_up, m)?)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_quantize, m)?)?;
    relief::register(m)?;
    planio::register(m)?;
    terrainio::register(m)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_mask, m)?)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_write_ter, m)?)?;
    terrainfresh::register(m)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_carve, m)?)?;
    m.add_function(wrap_pyfunction!(layerfold::block_materials, m)?)?;
    m.add_function(wrap_pyfunction!(layerfold::block_fold_policy, m)?)?;
    m.add_function(wrap_pyfunction!(layerfold::block_fold, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_warp, m)?)?;
    m.add("SURFACE_CLASS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_in_box, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_needs_climate, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_classify, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_lawns, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_sand, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::koppen_samples, m)?)?;
    climate::register(m)?;
    m.add_function(wrap_pyfunction!(blockgrid::block_chunk_grid, m)?)?;
    m.add_function(wrap_pyfunction!(terrainblock::build_block, m)?)?;
    m.add_function(wrap_pyfunction!(blockphoto::block_base_photo, m)?)?;
    m.add_function(wrap_pyfunction!(blockphoto::block_rgba, m)?)?;
    markrules::register(m)?;
    m.add_class::<blockphoto::BlockPhotoOverlap>()?;
    gutter::register(m)?;
    m.add_function(wrap_pyfunction!(farstandin::far_standin, m)?)?;   // 597
    m.add_function(wrap_pyfunction!(landcover::landcover_samples, m)?)?;
    m.add_function(wrap_pyfunction!(blockgrid::block_cached_grid, m)?)?;
    chunkcache::register(m)?;  // ChunkCache, CHUNK_CACHE_ABI 2: block_chunk_grid / block_cached_grid take it (PR #1835)
    m.add_function(wrap_pyfunction!(terrainblock::block_params, m)?)?;
    m.add_function(wrap_pyfunction!(terrainblock::block_height_at, m)?)?;
    m.add_function(wrap_pyfunction!(landcover::landcover_dry_west, m)?)?;
    // 564: merged
    tagindex::register(m)?;
    // (PR #1556, the next number): rail_bridge_ends, bus_wall_run; rail_pier_obstacles keeps a motorway's or trunk road's piers off the verge beyond its carriageway
    // (railways.PIER_SHOULDER_ON)
    railmesh::register(m)?;
    railstations::register(m)?;
    catenary::register(m)?;
    beammp::register(m)?;
    // 596: the road surface + bridge rewrite's shadow product and M0 audit (native/roadsys; BNE_ROADSYS=shadow); 600: M2's
    // heights squares (RoadsysSquare, roadsys_square, roadsys_blend; BNE_ROADSYS=heights); 603: M3's structures
    // (RoadsysEnds, roadsys_handover_zone: the deck ends' hand-over on the anchor's lattice, BNE_ROADSYS=structures;
    // road_exact's always-exact parts, "ho"); 606: M4's surface decks (roadsys_decks: decks from the road system's own
    // structure faces, BNE_ROADSYS=surface)
    parkplan::register(m)?;
    roadsysbind::register(m)?;
    tunnelrec::register(m)?;
    // 599: unalign::collider_unalign (colliders off the axis-aligned lattice, cdae.COLLIDER_UNALIGN_M)
    driveinputs::register(m)?;
    unalign::register(m)?;
    // 604 (603 and 605 kept for other branches): cip (architecture v2's compact per-cell inputs: the lossless cell
    // codec of named arrays and blobs; cip_encode_cell, cip_cell_info, cip_decode; server/cip.py, tools/build_cip.py)
    cip::register(m)?;
    missindex::register(m)?;
    // 610: RoadsysSegments(xsec=...): the road system's cross-sections from OSM's street tags (native/roadsys xsec.rs,
    // BNE_ROADSYS_XSEC=on)
    // 608: OSM's mapped road areas (area:highway=*): roadareas::oah_decode (a tile of tools/build_osm_road_areas.py,
    // server/osmareas.py), RoadsysAreas + RoadsysSegments(areas=, fit=) (native/roadsys areas.rs: the M0 audit of the
    // generated surface against them in every product built with areas; BNE_ROADSYS_AREAS=on: the carriageway edges'
    // soft targets), roadsys_areas_audit (tools/widecorpus/checks.py: today's road surface against them)
    roadareas::register(m)?;
    roadneeds::register(m)?;
    // 614: quality (the per-cell data-quality record, the adaptive plan's J2: quality_counts, quality_record,
    // quality_meta, quality_fields; server/quality.py, tools/build_cip.py's "q" section)
    quality::register(m)?;
    restartpolicy::register(m)?;
    // 611 (608-610 kept for other branches): natural (OpenStreetMap's mapped natural features, BNE_NATURAL_*: mapped
    // trees and tree rows, forests' leaf type, natural ground, cliffs along mapped lines, depth bands; server/natural.py)
    natural::register(m)?;
    seacodec::register(m)?;
    // 612 (608-611 kept for other branches): drivefeat (the mapped driving features: calming_apply, the speed
    // bumps / humps / tables / fords in a road plan's profile, BNE_CALMING / BNE_UNPAVED; server/calming.py)
    drivefeat::register(m)?;
    // 617: both 608 (areas) and 610 (xsec) in one binary; RoadsysSegments(areas=, fit=, xsec=) compose (the areas fit
    // sets the carriageway's total width and edges, the cross-section strips divide it)
    // 622: begin_exit, exit_guard_counts (the vendored PyO3's exit_guard: threads that would attach while the interpreter shuts down
    // park instead; CPython < 3.14 ended them with pthread_exit, a forced unwind through Rust frames that crashed or
    // hung the exit, server/fast.py's atexit hook calls it)
    m.add_function(wrap_pyfunction!(begin_exit, m)?)?;
    m.add_function(wrap_pyfunction!(exit_guard_counts, m)?)?;
    m.add_function(wrap_pyfunction!(exit_guard_test_callback, m)?)?;    // (a test kernel)
    // 623: road M5 (roadsys)
    // 624: snow_state / snow_preset / snow_regime / snow_band_depth / snow_band_table / snow_lake_share /
    // snow_wet_only / snow_selftest / snow_conditions (snow.rs: the winter W1 kernel, server/snow.py, BNE_WINTER /
    // BNE_WET_ROADS)
    // 625: SnowLook / snow_ela / snow_perm_possible / snow_evergreen, finish_far_photo(snow=) (snowlook.rs: the winter
    // W2 snow on the ground photos, server/snowcover.py)
    snow::py::register(m)?;
    weather_derive::register(m)?;
    snow_tables::py::register(m)?;
    roadlevels::register(m)?;
    // 640 (W3, see the end): snowroad.rs, server/snowroad.py
    snow_clock::py::register(m)?;
    snowroad::py::register(m)?;
    // 626: road M5 rounds 2-3 (roadsys: twins, widen_out, class / sign / rail clearance floors, mapped ranges,
    // RoadsysSegments(rails=), RSTILE06) on top of 624 and 625
    // 627: deck_shape(lhw=, nbi=): the deck ends' skew only as the abutment of a short structure's crossing, waterways
    // (kind 3) crossed too, the US bridge inventory's skew first (roadshape.py, nbiskew.py); its ends' audit numbers
    // 629: the tunnel plan T1 (roadsys tunnel.rs, tunaudit.rs, tunnelrec.rs; BNE_ROADSYS_TUNNELS)
    // 630 (628 kept for another branch): RoadsysEnds.ceil / RoadsysCeil (roadsys ceil.rs: the ground under a deck at
    // most at its soffit less 0.3 m, BNE_ROADSYS=surface; every evaluator of the physics ground,
    // roads.block_arch_raise), handover.rs End.junction
    // 631: the tunnel plan T1 round 2 (tunnel records' portals and floors)
    // 632: RoadsysCeil counts a ground road beside a deck within the deck's own need (ceil.rs allow), whatever other
    // decks were read (roadsys.ceil_of_cell's box)
    // 635 (633 and 634 kept for the tunnel and winter W3 branches): tpacks_* (terrainpacks.rs: the ledger, prune, cap
    // and one-time wipe of our photo packs in the game's terrain texture cache, server/terrainpacks.py)
    routemarker::register(m)?;
    terrainpacks::register(m)?;
    warm::register(m)?;
    // foot_landing_points, foot_landing (footlanding.rs, #1605: footbridges.add calls them)
    footlanding::register(m)?;
    launchcrash::register(m)?;
    // 636 (the tunnel branch's 633 renumbered over dev's 635): tunnel plan T1 round 3, the tunnel record's lids under
    // a road crossing over the tube kept (tunnel.rs StrokeIn.held), RoadsysSquare.tunnel_pins (the squares' targets as
    // without the record: roadsys.pins_near legacy)
    // 638: landing_ends / landing_chain (landings.rs: FAST_GAP's deck-end landings and their approaches, ported from
    // grading._Planner._landings_in / _landing_chain)
    m.add_function(wrap_pyfunction!(landings::landing_ends, m)?)?;
    m.add_function(wrap_pyfunction!(landings::landing_chain, m)?)?;
    // 639: roadwear::puddle_plan (a tile's puddles: sags, gutters, ruts) and
    // puddle_atlas_px (their masks)
    // 640 (637-639 taken on dev): winter W3 (snowroad.rs: snowroad_classes / zones / class_at / banks / look /
    // walk_slots / crossing_discs; SnowLook's road mask by (class, zone), 15 slots)
    // 641: roadwear::puddle_spots (a skin's puddles as spots for the mod's aquaplaning)
    // 649 (643 at first; 642 tunnels, 645 snow S1, 646 power plants, 647 air traffic, 648 trees): M5 round 8: roadsys_kept_ends / roadsys_approach_run / roadsys_ramp_dz (a short chain
    // keeps its profile's deck end where its approach ground lies in a hollow; the approach is ramped to it) and
    // embank_lift / embank_along (embank.rs: a mapped road's embankment the surface model's ground filter cut)
    // 666 (650-665 taken on other branches): the abutment's seat as the hand-over decides it (roadsys handover.rs
    // seat_plan: roadsys_seat_plan; roadsys_handover_zone's zpre / tops, RoadsysEnds.seat_band)
    m.add_function(wrap_pyfunction!(embank::embank_lift, m)?)?;
    m.add_function(wrap_pyfunction!(embank::embank_along, m)?)?;
    guideink::register(m)?;
    pitches::register(m)?;       // (sports pitches' lines: pitch_tags / pitch_lines / pitch_within / pitch_chunks)
    // 644: snow::snow_band_table_relief (W2's band table cut to the cell's real relief; 642 / 643 are taken by the
    // tunnels' and the roads' branches)
    // 647: airtraffic::adsb_compact / adsbdb_route (live air traffic: an ADS-B network's answer as the mod's rows, an
    // adsbdb route; server/airtraffic.py; 645 snow, 646 power plants are taken on other branches)
    m.add_function(wrap_pyfunction!(airtraffic::adsb_compact, m)?)?;
    m.add_function(wrap_pyfunction!(airtraffic::adsbdb_route, m)?)?;
    // 648 (645-647 are taken by the snow S1, power plant and air traffic branches): phenology::leaf_calendar (the trees' leaf cycle at a place); texdds derive "coverage:REF[:SCALE]" (the winter
    // twig cards' opacity mips keep their drawn share: no LOD pop)
    // 649: the M5 round 8 kernels above (roadsys_kept_ends / approach_run / ramp_dz, embank_lift / along), so that a
    // 644 module, which lacks them, fails fast.require
    // 650: the GPU service (gpu_info / gpu_last / gpu_stats / gpu_allowed / gpu_note_pose / gpu_gate / gpu_trim) and
    // RGBA integer mips in mip_levels_fast (bc7.mips)
    // 651: the terrain block's elementwise kernels on par's threads (dm_vec, geo_tile_of, dem_sample, sea_cell_lookup
    // with the GIL held, landcover_classify, block_chunk_grid / block_coordinates / block_up): the same bits on any
    // number of threads (645-650 are taken by other branches)
    // 652: paintpar.rs (the ground photos' tone paint on several threads, the same bytes; paint_step_ms)
    // 655 (645 was below dev's 648; 649-652 landed first): local weather S1, snowobs.rs (snowobs_*: the IMS / GIBS readers, the ground under their pixels, band
    // counts, observed snowlines) and snowfield.rs (snowfield_*: band tables on the absolute 150 m grid fused with the
    // observed cover; server/snowfield.py, tools/snowobs_probe.py)
    snow_grid::py::register(m)?;
    snowobs::py::register(m)?;
    snowfield::py::register(m)?;
    gamelog::register(m)?;
    // 733 (tq728): lake ice, snowice.rs (snowice_rows / snowice_ims / snowice_heights / snowice_selftest), snow_lakes_in /
    // snow_ice_as_read and SnowLook's S1 tables of 8 columns, each row's lake ice in the last two (server/snowfield.py ICE_NATIVE, server/snowcover.py LOOK_NATIVE)
    snowice::py::register(m)?;
    snowpack::py::register(m)?;
    snow_session_py::register(m)?;
    roadforcing::register(m)?;
    // 656 (642 at first; 643-655 taken): snow.rs road water: the film a drained pavement keeps (texture 0.5 mm +
    // Gallaway's rain film), the sun's evaporation at the Penman radiation share, the air's by the vapour deficit,
    // black ice from a 0.05 mm film (grip pass 2)
    // 662: rail_profile's 12th constant (TUNNEL_NEED_M: a rail tunnel's bed under the ground, railprof tunnel_bed) and
    // FarState.forget_shown (a far tile the mod never had: sent again, the user's report #1, 2026-11-28) and
    // rail_tunnel_bed (railprofile.tunnel_beds: a tunnel chain laid once, the same in every window)
    // 663 (650-662 are queued / claimed on dev and other branches): powerplants.rs (pp_box, pp_structure,
    // pp_shell, pp_layout, pp_seed) and the host's plant geotile tracker (trackers/pose.rs: plant_geo)
    // 664: the road paint-list decode (Codex port 9): roadnet::surfaces regional_unpaved and SurfaceRules
    // merged_surface / osm_surface_column / regional_rows, roadnet::columns::rule_row_index (RuleTable.rows),
    // roadnet::levelkinds range_snapshot / range_todo (roads._cell_ranges), roadnet::cachecols::road_cache_items
    // (roadlayercache.decode) and gsrows::gradesep_styles (gradesep._layer_rows); the native train of 2026-11-28
    // carries 662 (rail tunnels, far swaps) and 663 (power plants) with it: 664 has every kernel of the three
    radio::register(m)?;
    gamelifecycle::register(m)?;
    // 654 (the tunnel branch's kernels; 645-653 are taken by other branches): tunnel plan T1 round 5, legacy per tunnel:
    // RoadsysSquare.tunnel_lines (each tunnel range on a pin line's stroke, in place of tunnel_pins' nearest one) and
    // roadsys_pins_legacy (square.rs legacy_weights); tunnel_underwater_kinds (tunnelchain.rs: an underwater tunnel's
    // dry stretches a box, never open for want of cover, BNE_ROADSYS=surface; Fort McHenry, 2026-11-26);
    // tunnel_copy_groups (tunnelchain.rs: one tunnel piece's copies from several map cells, one part of a network:
    // roads.TunnelProfiles' canonical networks); tunnel_twin_hold (side-by-side underwater bores at one floor),
    // tunnel_holes' band (an underwater box's mouth band cut), t1g's tunnel_bore_rows (rows of 3+ bores, one tube) and
    // tunnel_row_kinds (side-by-side bores' sections as one: a box beside a box). (t1g's tunnel_portal_rows and t1h's
    // tunnel_portal_ramps / tunnel_stagger_pins are gone with 659: the one profile through the portal replaces them.)
    // 659 (655-658 are taken by other branches): the tunnel kernels above on dev's 649, and t1j's one profile through
    // an underwater portal (tunnelapproach.rs: tunnel_approach_lines, tunnel_profile_bounds, tunnel_approach_apply, tunnel_mid_joins)
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_approach_lines, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_approach_walks, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_deck_ahead, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_portal_arms, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_brow_up, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_profile_bounds, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_approach_apply, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_approach_blends, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_mouth_ramps, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_mouth_sides, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_own_ends, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_mouth_lower, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_mouth_high, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelmouth::tunnel_mouth_mates, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelroom::tunnel_first_metres, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelroom::tunnel_portal_room, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelapproach::tunnel_mid_joins, m)?)?;
    // 667 (665-666 are taken by other branches): the tunnel kernels above (654, then 659 on their branch) on dev's 664,
    // and t1k's tunnel_lanes_in_box (tunnelchain.rs: the safety net, a road's lane inside an underwater box's clear space)
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_lanes_in_box, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_shell_plan, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_roofs_cover, m)?)?;
    m.add_function(wrap_pyfunction!(tunnelchain::tunnel_mouth_aprons, m)?)?;
    // 669 (668 is dev's Earth Radio): shared tube walls and shoulders, flush mouth terrain, crossing-constrained portal
    // hoods and t1k round 4's shared shell cuts at diverging lanes (tunnelchain.rs), on dev's 668
    // 670: deck seat kernels: seat_plan / zone_tops, wire_assembly_cull, the roadsys_reads feature selector,
    // roadsys_decks skew_query and roadsys_ceil_covered_box
    // 671: roadsys_end_groups for the deck seat hand-over.
    // 672 (670-671 are the deck seat's): roadstate.rs (roadstate_eval / site / smooth / ease / delay_s / synth /
    // edge_wet: the road state per road geotile, server/roadstate.py; the local road state L1, first claimed as 665)
    tilepacks::register(m)?;
    tilevotes::register(m)?;
    roadstate::py::register(m)?;
    roadsites::register(m)?;
    // 675: the finished road deck partitioned into bounded collision-only pieces.
    m.add_function(wrap_pyfunction!(deckpieces::deck_pieces, m)?)?;
    // 676: meshtrim deck_overlay_clamp (legacy deck sidewalk strips clamped to their own trimmed slab).
    // 677: deterministic carriageway solver (iteration cap, no wall-clock limit, diagnostics; carriageway_profiles returns None on failure).
    // 678: class12 decode and class-based Mapterhorn ground filtering.
    // 678 is reserved for D2 T1/T2 (class12 Mapterhorn source classes, branch d2-t12-sources); it is not on dev yet.
    // 679 (snowpack.rs, the planet snow pack's format: decode, replay, canonical encoder). It was first claimed as 676
    // (675 and 676 went to deckpieces and meshtrim on dev). snowpack::py::register is the one call at the 655 block above.
    // 681 (680 is claimed by radio-s13a-impl): snowpack.rs v1 replay bindings SnowShard.point / road_levels, the
    // saved-state caps and snowpack_sample(h0) for server/snowpack.py (W5 J5; the dev 679 binary lacks them).
    // 682 (tq259): the far slot leases (server/farowner.py). restore_batches takes the publish callable,
    // restore_publish / restore_finished act by lease (never by key), start_renewal admits through _far_admit.
    // Every caller passes the new signatures. 682 collided with pr1588-fix's airport kernels (and
    // 683-695 are taken on other branches), so this is 696 = fast.MIN_VERSION; the interface itself
    // is identified by name, FAR_LEASE_ABI (host/restore.rs), which fast.require_far_lease checks.
    // 685 (682 and 683 are claimed on other branches, 684 by tq230 speed5): roadsys prof.rs QP_FORMAT 8, a crossing's
    // floor held over the crossed face (FACE_*), BNE_ROADSYS heights / surface only (HEIGHTS_KERNEL, SURFACE_KERNEL).
    // 686: QP_FORMAT 9 (685's constant stayed 7): the face floors at matching points of the two roads (prof.rs
    // face_pairs: the lower road's point under the deck's, not its crossing station; a skewed crossing over a graded road).
    // (686 also put the crossed faces' edges in square.rs SqStroke.floors, chain_heights' holds: cut in tq259 r15,
    // Codex r259m P2-2: holds not derived from the face constraints the solve admitted; the crossings' own stations only.)
    // 697 (tq265 friday merge): winter-dev-races' 696 (far slot leases) + roads-general-rule's 694 (QP_FORMAT 11)
    // + roads-worse-fix's 695: one number above all three; the roadsys guards stay 697 (KernelFloorTest).
    // 698 (tq265 friday merge, native rebuild; winter's merge recipe): winter's far slot leases renumbered above
    // the roads' 697, = fast.MIN_VERSION (the interface itself is still FAR_LEASE_ABI 1).
    // 708 (the road train, 2026-12-26: PRs #2206, #2203, #2141, #2200, #2201 and #2166 on dev's 704; their branches all
    // still said 703, so an older module without their kernels passed the start check; 705 and 707 are claimed by #1588
    // and #1565): roadsys QP_FORMAT 15 and SQ_FORMAT 12, the tunnel kernels' new arguments (tunnel_clear_lanes,
    // tunnel_mouth_ramps, tunnel_end_walls, tunnel_is_fork, tunnel_approach_apply), deck_trim_overlaps' seventh and
    // eighth values, deck_follow_held, abut_between, bank_top, the lanes' laneclear / parkclear / vegseat /
    // shellbottom / dualpair kernels. = fast.MIN_VERSION and the roadsys guards (KernelFloorTest).
    // 709 (the road train's drives, 2026-12-27; a 708 module has the old rows): roadsys net.rs Stroke.outer (through
    // lanes past a left and a right fork at once) and Stroke.hang (squeezed lanes move over gradually), ceil.rs
    // (a small road's fill at a tunnel's mouth); SQ_FORMAT 13, PIECE_FORMAT 3.
    // 710 (three faults of the road train's pictures, 2026-12-27; a 709 module has the old heights): roadsys endmatch.rs
    // lifts_held (a deck end's lift fades out in its own part, UP_GRADE), tunnelmouth.rs in_width (a street over the lid
    // does not hold a mouth up whose cut is the portal's own sample alone), levelrules.rs Prm.end_node, the level
    // layer's 21st parameter (a 709 module ignores it without an error). SQ_FORMAT and PIECE_FORMAT stay: neither
    // record is made with the three, and a mapped range is in their segments' digests.
    // The crossed-face hold (the crossed faces' edges as chain_heights' holds in SqStroke.floors) was cut (tq259 r15); a crossing's own stations only.
    // roads-worse-fix's own note: (695, tq259 Codex r238c / d259, THE CUT: SQ_FORMAT 7, the record names each run end's owner tunnel end, rule P's moved portal shelved (a portal is the mapped end), the stub rule in the record, legacy one question per tunnel range, KEEP_ARMS_MAX 16 in resolve_joint and both case readers, a mouth arm never a ramp nor a ramp's deck, floors in the square key; roadsys_tunnel_mouths 10-tuple (owner feature, owner point, inner); roads-general-rule renumbers above, 696); (694, tq257 Codex r238b #1-#4: SQ_FORMAT 6, one pairing rule at a node (resolve_joint: active mouths by the legacy flags, then a maximum matching first by rank), the keep problem stored (kcases), one legacy question per tunnel end (tq), tunnel_lines 7-tuple (tuns 9-tuples: dx per end, r238b #4), roadsys_pins_legacy (questions, flags, case blob; tuns 8-tuples); 693, tq255 Codex r238a #3: SQ_FORMAT 5, mlows apart from lows, keep_by tagged by tunnel, tunnel_lines keep groups, roadsys_pins_legacy kws / kbuilt / klegacy; 692, tq255 Codex r238a: keep_ends pairs one deck arm with one tunnel arm per joint (direction, flow), tunnel_goes_on shared by the record and the mapped fallback, loops read per end; 690 / 691 are roads-general-rule / waterfloor; 687: roadsys_end_digs, tq240 S1; 688: square.rs keep, SQ_FORMAT 3: a deck end at a tunnel's mouth keeps its ground; 689: keep_ends pass, dig_w = max(kept base, mouth), roadsys_pins_legacy kw, roadsys_end_digs removed, SQ_FORMAT 4)
    jobtrace::register(m)?;   // (the opt-in job trace, tq384 stage 0; JOBTRACE_ABI 1 names its interface)
    demledger::register(m)?;  // (tq334's session answer ledger; DEM_LEDGER_ABI 1 names its interface)
    launchmonitor::register(m)?;
    species::register(m)?;   // (vegetation's species rules, species.rs, PR #1545 (ambafatima); not called by the server yet)
    m.add_class::<nvdb_marks::Nvdb99Index>()?;
    m.add_function(wrap_pyfunction!(nvdb_marks::nvdb99_next, m)?)?;
    m.add_function(wrap_pyfunction!(nvdb_marks::nvdb99_index, m)?)?;
    m.add_function(wrap_pyfunction!(nvdb_marks::nvdb99_match, m)?)?;
    // 704 (outside-train-1222, one number for the train): rail_seg_hits (PR #1718), nvdb99_* (nvdb_marks.rs, PR #1621)
    // and sidewalk_mesh2's kind 2, a slab with a vertical back (PR #1614, BNE_MAPPED_FOOTPATHS only).
    // 711 (the reviewed branches of 2026-12-27 together): roadsys QP_FORMAT 16 and SQ_FORMAT 14, the new kernels and the
    // changed arguments of tunnel_mouth_ramps, structure_widths and others: listed in server/fast.py's note of 711.
    // 712 (tq712; 705-711 are taken): the winter road kernels' results (snow.rs, snowpack.rs, roadstate.rs) changed under
    // 704, no new interface: a 704 module from before them must not pass fast.MIN_VERSION.
    // 716 (2026-12-28): 711 and 712 together, no other change: a module of only one of them must not pass.
    // 717 (the lanes of 2026-12-28 together): 713 (PRs #2272-#2279): frontage_refine, line_thin, line_thin_xy, seg_dists,
    // ring_area2 (their Python is gone), loop_crossed_any, openclear::over_tunnels; and without a new call: deckground.rs'
    // and segment_crossings' boxes, countrymap.rs' run boxes, islands.rs' way home, restore_tiles.rs' photo digest.
    // 714 (Rust wave 2): the ports of PRs #2158, #2159, #2163, #2165, #2168, #2169, #2170, #2211, #2216, #2218, #2219 and
    // #2220, listed in server/fast.py's note of 717; each module has its own ABI constant.
    // Also in 717: roadsys QP_FORMAT 17 (PR #2137, no road dug under the sea: roadsys.HEIGHTS_KERNEL and the others 717),
    // survey_relief (SURVEY_RELIEF_ABI 1) and demsample.rs' kept buffers,
    // and vegmask.rs' thin_tops on a flat grid (the tree group: the same tops, no new call).
    // 718 (Rust wave 3, 715 on its branch): the launcher's, installer's and parking plans' ports, listed in
    // server/fast.py's note of 718; each has its own ABI constant.
    // 726 (the joined lanes, PRs #2309 and #2310, landed together with wave 3): osm_own_way_lanes
    // (OSM_WAY_LANES_ABI 1), snap_junctions' oneway (SNAP_JUNCTIONS_ABI 2) and AUTOBAHN_LANE_M 3.7.
    // Also in 726: Rust wave 4 (718 on its branch; PRs #2123, #2134): routing, geocoder, places and the launcher's policy,
    // listed in server/fast.py's note of 726; each has its own ABI constant.
    // Also in 726: Rust wave 5 (703 and 718 on its branches; PRs #2122, #2124, #2133, #2135): installer, memory profiles and
    // watchdog, CPU placement, host streams, profiler, settings, launcher, add-ons and radio, each with its own ABI constant
    // (PreloadQueue, RamGate.share and traffic_visuals have no Python caller: the Python there does more).
    // 728 (PR #2313; 727 was never released): the fourth tunnel batch: tunnel_sill, deck_tube_room,
    // tunnel_level_joined, and tunnel_sections_buried / tunnel_chain_nodes with other floors (TUNNEL_SHAPE_ABI 1).
    // 729: the bridge landing: the bridge supports' lines_near_box, clear_of_lines and pier_obstacles (PR #2319,
    // BRIDGE_SUPPORTS_ABI 1), and the eighth bridge batch (BRIDGE_ENDS_ABI 2, RAIL_DECKS_ABI 1, roadsys QP 18 / SQ 15).
    // 734 (PR #2224; 730 to 733 are taken by other branches): parts of the kernels (climate, dm, pmtiles, roadnet, roadwalls,
    // snow, specs and others) in files of their own, which the Rust world server reads too; the same results, no new call.
    // 735: the lanes through roads (PR #2373): underpass_offsets' hold, pins and eighth setting, width_rejected's ramps, and
    // other heights of gradebins and approach_add (UNDERPASS_ABI 2, WIDTH_REJECTED_ABI 2); with tq 781, the launcher's shader
    // store stamp (SHADER_STAMP_ABI 3).
    // 736: never shipped (a build with the fifth tunnel batch, PR #2389, which waits). In 738: PR #2380, the transport's blocked
    // reads ended on Windows (PR #2396) and terrain_failed's log line for a place that was left (PR #2397).
    // 737: the Rust waves 6 to 10 (PR #2381). PR #2128 (wave 7): road tile requests, road layer and layout caches, level ranges, tunnel
    // portals, bridge chains and curves, the sea tiles' low roads, listed in server/fast.py; each has its own ABI constant.
    // With it, PR #2124's later part: host/pool.rs (POOL_WATCH_ABI 2: PoolCpu, pool_cpu_seconds,
    // pool_oldest, pool_overdue, pool_cap, pool_open, pool_choose) and RamGate's low_s, note and warning (RAM_WATCH_ABI 2).
    // 738: the launcher and add-on ports (PRs #2384 to #2388 and #2390 to #2393): EXTERNAL_ENV_ABI, APP_PERMISSION_ABI,
    // LAUNCH_DESKTOP_ABI, ADDON_ARCHIVE_ABI, COMPANION_PROCESS_ABI and ADDON_STORE_ABI. With it, PR #2365's part:
    // APP_PICKER_ABI (app_dialog_candidates, app_picker_command, app_path_entry), in place of app_dialog_tools,
    // app_dialog_command and app_path_prompt, whose callbacks could wait under a Rust frame.
    // 739: the outside contributors' batch (PRs #1595, #1620, #1622 to #1624, #1640, #1669, #1673, #1799, #1883, #2225, #2339 to #2345,
    // #2353, #2377) with SR16_ABI, SHOP_WALLS_ABI, NORWAY_ROCK_ABI and NVDB_WIDTHS_ABI, and five ports: sea rasters and water polygons
    // (SEA_RASTER_ABI, SEA_POLYGONS_ABI; PRs #1966, #1976), canopy (VEG_CANOPY_ABI; #1946), fence projection (FENCE_PROJECTION_ABI;
    // #2401), the DEM mirror's prune and the bounded raster codec (DEM_MIRROR_ABI; #2013).
    // Also in 739: nothing that can wait under a Rust frame in the launcher (from PRs #2366, #2378): APP_LINUX_QUESTION_ABI 2,
    // LAUNCH_CONSOLE_ABI 2 and LAUNCH_DESKTOP_ABI 2 take plain values; Python looks up programs, starts them and writes the log.
    // With it, PRs #2403 to #2410: the AI's navigation profiles (NAV_PROFILE_ABI 1; #2403), random road starts (RANDOM_ROAD_ABI 1;
    // #2404), the power plant stream (PLANT_STREAM_ABI 1; #2406), the level start place (START_PLACE_ABI 2; #2408) and the route
    // shields' spacing (SHIELD_SPACING_ABI 1; #2410). #2409 keeps SURVEY_RELIEF_ABI 1; #2405 and #2407 are the launcher's.
    // 740 (on its branch, shipped with 742): the ninth bridge batch: bridge_forks and bridge_span_beside (planends.rs,
    // BRIDGE_ENDS_ABI 3), bridge_pier_columns (bridgepiers.rs, BRIDGE_SUPPORTS_ABI 2), and roadsys' gap where two decks part
    // (nosefill.rs, deck.rs; QP 18 / SQ 15 stay).
    // 742: the highway signs (PRs #2411 to #2419), each part with its own ABI constant, all 1: ROUTE_STATIONS_ABI, HIGHWAY_ROUTES_ABI,
    // SIGN_GEOMETRY_ABI, GANTRY_ABI, SIGN_LAYOUT_ABI, GUIDE_MESH_ABI, GUIDE_INK_ABI, ROUTE_MARKER_ABI, SIGN_PAVEMENT_ABI. The terrain
    // shadow fit (PR #2422), SHADOW_BATCH_ABI 1: ShadowMarch, SunRow, sun_limit, sun_angles and sun_winner in place of shadow_horizon
    // and sun_scores, so that a worker sleeps outside the native calls. The colour filters (PR #2424), COLOUR_BATCH_ABI 1:
    // ColourBlur, ColourRatio and SeamComponents in place of colour_blur and colour_ratio, seam_components without its pace
    // argument. The elevation sampler (PR #2426), DEM_SAMPLE_ABI 1: dem_begin and its state in place of dem_sample; the host
    // answers its tile and polar requests between the calls. exit_guard_test_callback: only test_exit_guard.py calls it. The
    // terrain block writes its positions and heights straight into their output rows (from PR #1967; no new call, the same
    // results). The launcher's waits (PRs #2428 and #2429) loop in Python, one native call per step: GAME_LIFECYCLE_ABI 2,
    // LAUNCH_MONITOR_ABI 2, STEAM_ECHO_ABI 2 and SHADER_STAMP_ABI 4. The session
    // pins and the manifest files (PR #2430) wait and write in Python: MANIFEST_ABI 2 and SESSION_PINS_ABI 2.
    // The baked packs' and the turbine index's files (PRs #2431 and #2433) are listed, locked, read and written in
    // Python: BAKE_PACK_ABI 3 and WIND_TURBINE_ABI 3.
    // 743: three more waits moved out from under a Rust frame. The private cliff assets (PR #2434), STOCK_ASSETS_ABI 2:
    // stock_cached, stock_publish, stock_models, stock_index, stock_slots, stock_maps and stock_check_dds in place of
    // stock_prepare. The provisional terrain and the shared photo (PR #2436), PROVISIONAL_ABI 1: provisional.rs only decides,
    // earthd waits (provisional_running / _graded / _first / _build / _rebuild / _refresh / _publish and standin_once are gone).
    // The deadline scheduler (PR #2437), SCHED_ABI 1: SchedCore in place of Sched and Lane, whose threads and futures are
    // server/v2host.py's. The far field: the bulk restore's waits, cache reads and loop callbacks in farrestore.py (PR #2438),
    // FAR_RESTORE_ABI 1 (FarRestorePlan in place of restore_batches / _publish / _finished); the swap groups' heights compared as
    // they are, single precision too (PR #2441), FAR_DELTA_ABI 1 (far_group_deltas_f32); the horizon's distance, extent and
    // radius (PR #2442), FAR_SIGHT_ABI 1; the build pump's calls into the server in earthd.py (PR #2447), FAR_PUMP_ABI 1
    // (FarState.pump is set from there); the rebase cover's boxes indexed (PR #2448, the same results, no new name);
    // the far ground's cut mixes each source row once (cut_ground, PR #2446, the same bytes, no new name); the far textures'
    // sizes and the viewing square's highest ground (PR #2456), FAR_SIZING_ABI 1 (far_pvs_region_top); the far visibility's
    // camera decisions (PR #2457), FAR_CAMERA_ABI 1 (far_pvs_region, far_pvs_class, far_pvs_ppr); the far
    // visibility's rays (PR #2455), FAR_RAYS_ABI 1 (far_pvs_misses; far_pvs borrows its height planes); the photos'
    // zoom and pixels (PR #2459), PHOTO_BUDGET_ABI 1 (photo_ground_res, photo_zoom_for, photo_request, photo_pixels); the
    // players' votes on a far tile's width (PR #2476), TILE_VOTES_ABI 1 (TileVotes). The pose's decisions
    // (PR #2454), POSE_FLOW_ABI 1 (pose_motion, _hold, _behind, _check, _priority, _moving, _release, _map, _zoom, _pause,
    // _ready, _visible) in place of connection_pose, tracker_pose and traffic_pose; posehost.py calls the services. The
    // mod's bridge decks (deckspans.py's numpy, the same results): BRIDGE_STEPS_ABI 1 (bridge_step_tiles, PR #2452),
    // DECK_SPANS_ABI 1 (deck_chains, deck_indices, deck_line_dist, deck_message, PR #2450) and BRIDGE_LANE_ABI 1
    // (bridge_lane_pick, bridge_on_path, PR #2449).
    // Also in 743: the map's and the high flight's texture widths (PR #2478), MAP_SCREEN_ABI 1; the far visibility's
    // snapshots, taken before the texture services are asked (PR #2479), FAR_REVEAL_ABI 1; the finished far tiles' claims and
    // send order (PR #2480), FAR_COLLECT_ABI 1; the live retextures' schedule, terrain jobs asked outside the state lock (PR
    // #2481), FAR_JOBS_ABI 1.
    // 744: the background imagery's order and limits (PR #2482), WARM_POLICY_ABI 1; the terrain textures' borders (PR
    // #2485), TEXTURE_GUTTER_ABI 1; the texture folded down the skirts (PR #2486), SKIRT_UV_ABI 1; steep rock faces (PR
    // #2487), ROCK_MASK_ABI 1; the rock walls' fields, chart coordinates, triangles, normals and colours (PRs #2490, #2491,
    // #2494, #2495 and #2496), WALL_FIELD_ABI 2, ROCK_UV_ABI 2, ROCK_GRID_ABI 1, ROCK_RIDGE_ABI 1 and ROCK_BANDS_ABI 1; the
    // cliff faces' choice (PR #2492), FACE_AXIS_ABI 1; the far cliffs' weights (PR #2497), CLIFF_WEIGHT_ABI 1; the projected faces' choice
    // (PR #2500), CLIFF_PROJECT_ABI 1, and the rock tint and cliff colours (PR #2502), CLIFF_TONE_ABI 1. Road rules shared with the native server (PRs #2483, #2488 and #2498): the same roads, no new name.
    // 745: CLIFF_WEIGHT_ABI 2 and CLIFF_TONE_ABI 2: the inputs' precision as arguments (later commits of PRs #2497, #2502);
    // CLIFF_JOIN_ABI 1 (PR #2504) and AMBIENT_MESH_ABI 1 (PR #2508).
    // 745: the fifth tunnel batch (PR #2389, with PR #2398), TUNNEL_SHAPE_ABI 2: tunnel_ramp_feet, tunnel_open_at_ramps,
    // tunnel_open_in_lanes, tunnel_floor_reach and tunnel_mouth_mates are new; LevelLayer.rules has other tunnel ends,
    // tunnel_cover_askew says which roads run along, tunnel_clear_lanes and arch_beside take more. The level rules the native
    // server shares (PR #2503) have no new name.
    // 746: the launcher's traffic models (ambientstock.py, ambientagent.py): VEHICLE_PARTS_ABI 1 (PR #2509), TRAFFIC_DAE_ABI 1
    // (PR #2510), TRAFFIC_JBEAM_ABI 1 (PR #2511), TRAFFIC_OFFSETS_ABI 1 (PR #2512) and TRAFFIC_ARRAY_ABI 1 (PR #2515). The offline
    // worker's requests and start (jobworker.py): JOB_REQUEST_ABI 1 (PR #2516) and WORKER_INIT_ABI 1 (PR #2521). The late ground
    // (lateground.py): LATE_AREA_ABI 1 (PR #2518) and LATE_CHANGE_ABI 1 (PR #2519). The terrain's sample grids and height steps
    // (heightmap.py, farfield.py): TERRAIN_GRID_ABI 1 (PR #2522). The same results as the Python they replace.
    // 747: the geotiles (geotiles.py): GEO_OWNERSHIP_ABI 1 (PR #2523) and TILE_SEARCH_ABI 1 (PR #2524). The local road weather
    // (roadstate.py): ROAD_DISPLAY_ABI 1 (PR #2525), ROAD_SITES_ABI 1 (PR #2526), ROAD_LEVELS_ABI 1 (PR #2527), ROAD_REVISION_ABI 1
    // (PR #2531) and ROAD_DELIVERY_ABI 1 (PR #2532). The hourly snow records (snow.py): ROAD_FORCING_ABI 1 (PR #2530). The same
    // results as the Python they replace. The rails over roads (PR #2534) are found faster, with no new name.
    // roadsys: one height for a bridge and its ramps (PR #2540), QP_FORMAT 19 and SQ_FORMAT 16.
    // 748: the sixth tunnel batch (PR #2536): tunnel_end_lids, and the tunnel kernels' other arguments and results. roadsys
    // handover.rs: no slot in a ramp's lane at a bridge's end (PR #2543); QP_FORMAT 19 and SQ_FORMAT 16 stay.
    // 749: blocks of 640 cells of small ground facts instead of 192 where memory is short (PR #2545): fewer steps, the same bytes;
    // a 748 module stays good (fast.MIN_VERSION 748).
    // 750: lake ice (tq728; 713, 733, 743 and 790 on its branch, never shipped): snowice.rs (snowice_rows / snowice_ims / snowice_heights), snow_lakes_in / snow_ice_as_read,
    // far_global_size, and SnowLook with S1 tables of 8 columns, not of 6 (SNOWLOOK_ABI 4).
    // 751: the approaches of imported 3dmr bridges (port of PR #1615): modelbridge.rs model_bridge_approach, MODEL_BRIDGE_ABI 1.
    // natural.rs: a mapped tree's species before its genus, an unknown name is no broadleaf (from PR #1608; natural.VERSION 2).
    // experiment/core.rs knows BNE_NODE_MARKINGS, BNE_ROAD_ENDS, BNE_CALMING and BNE_3DMR_LOD. The roadsys kernels stay as they are.
    // 752 too: experiment/core.rs knows BNGE_FULL_SPEED (the Experimental page's switch, Windows only).
    // 752: the seventh tunnel batch (PR #2578), TUNNEL_SHAPE_ABI 3: tunnel_open_beside_streets and tunnel_joint_cover are new,
    // tunnel_clear_lanes takes and returns more, LevelLayer.rules takes the tunnels for a longer bridge over an underpass (off:
    // core.rs PAST_TUNNELS), gradebins gives other ground beside a tunnel's open section. The roadsys kernels stay as they are.
    // 753: TUNNEL_SHAPE_ABI 4: LevelLayer.rules carries a bridge that the map ends over an underpass on past it again, both corners
    // clear of it, 40 m at most and not one a car wide (levelrules/core.rs past_tunnels; off in 752).
    // roadsys too (PR #2573): bridges that go on into each other at a junction stay at one height (deck.rs), a bridge to its
    // road's very end ends there (net.rs), a ramp under another bridge at its measured height (prof.rs): QP_FORMAT 20, SQ_FORMAT 17.
    m.add("VERSION", 753)?;  // (753: bridges past an underpass and bridges that go on at a junction (PR #2573), note above; 752: the seventh tunnel batch (PR #2578), note above; 751: the imported bridges' approaches, the mapped trees' species and four more settings, note above; 750: lake ice, note above; 749: larger blocks of small ground facts, note above; 748: the sixth tunnel batch and the ramps' lanes at a bridge's end (PRs #2536 and #2543), note above; 747: the geotiles' owners and nearby search, the local road weather's plans and the hourly snow records (PRs #2523 to #2527 and #2530 to #2532), note above; 746: the traffic models, the offline worker, the late ground and the terrain grids, note above; 745: the fifth tunnel batch, note above; 744:the shared road rules, the background imagery's order and the terrain textures' borders, note above; 743: the cliff assets, the provisional terrain, the scheduler and the far field without waits, the bridge decks' kernels, note above; 742: the highway signs, the terrain shadow fit, the colour filters and the elevation sampler, note above; 739: the outside contributors' batch and five ports, note above; 738: the launcher and add-on ports, note above; 737: the Rust waves 6 to 10, note above; 736: never shipped, note above; 735: the lanes through roads with tq 781, note above; 734: PR #2224, note above; 729: the bridge landing, note above; 728: the fourth tunnel batch, note above; 726: the joined lanes, note above; 718: Rust wave 3, note above; 717: the lanes of 2026-12-28 together, note above; 716: 711 and 712 together, 2026-12-28, note above; 711: the reviewed branches of 2026-12-27 together, note above; 710: three faults of the road train's pictures, 2026-12-27, note above; 709: the road train's drives, 2026-12-27; 708: the road train, 2026-12-26; 704: rail_seg_hits and the nvdb99_* kernels; 703: tq567 / tq557 release rebuild: decslice.rs and decslice_core.rs, the decision digests (dec_canonical / dec_ring / dec_slice_digest / dec_dep_digest / dec_node_index), dec_ways_record / dec_ways_parse / dec_merge and DEC_SLICE_RULE (decisions.SLICE_NATIVE); 702: species.rs, vegetation's species rules (#1545; SPECIES_ABI 1), in the one 702 rebuild with tq334's dem_ledger_* (701 is left to #1588; the branch merging second keeps one 702 line and joins the notes); 700: jobtrace_*, tq384 stage 0; 699: roadtone green_cast, a tone row's 10th column (paved / concrete green-cast margin), tq340 (the integrator renumbers: m1refine-299, pr1528-review, pr1556-review also claim 699); 698: winter's far slot leases above the roads' 697, friday merge; 694: QP_FORMAT 11 landing knot bounds whatever the centre's credit, tq255; roads-worse-fix holds 693: the branch landing second renumbers above the other; 690: QP_FORMAT 10 landing_dig, tq252 (R2's profile_pin_field qtaper and the face-edge holds cut in tq259 r15, Codex r259m); 687: roadsys_end_digs, tq240 S1; 688: square.rs keep, SQ_FORMAT 3: a deck end at a tunnel's mouth keeps its ground; 689: keep_ends pass, dig_w = max(kept base, mouth), roadsys_pins_legacy kw, roadsys_end_digs removed, SQ_FORMAT 4)
    Ok(())
}
