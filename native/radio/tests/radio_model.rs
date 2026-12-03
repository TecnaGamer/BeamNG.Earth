//! Offline S9 reference points and receiver scenarios. Distances and fields
//! come from the published tables and hand-built geometry. All clocks are fixed.
use radio::{
    horizon::{knife_edge_db, Cover, Horizon, Ridge, DIRECTIONS},
    propagation::{
        am_ground_dbu, am_sky_dbu, fm_field_dbu, quality, reach_km, shadow_db, Position, Service,
        Sun,
    },
    tuner::{
        Band, CatalogueError, Pose, Region, Station, Tick, Tuner, HANDOFF_S, HOLD_S, MAX_STATIONS,
        SCAN_DWELL_S,
    },
};

fn near(value: f64, want: f64, tolerance: f64) {
    assert!(
        (value - want).abs() <= tolerance,
        "got {value}, expected {want} ± {tolerance}"
    );
}

fn location(lat: f64, lon: f64) -> Position {
    Position::new(lat, lon).expect("fixture coordinates")
}

#[test]
fn fm_60_dbu_contours() {
    // ERP (kW), HAAT (m), the fit / FCC distances (km) in the propagation table.
    for (kw, height, fit, fcc) in [
        (6., 100., 27.5, 28.3),
        (25., 100., 40., 39.1),
        (50., 150., 53.5, 52.2),
        (100., 299., 72.4, 72.3),
        (100., 600., 91.6, 91.8),
    ] {
        let (mut lo, mut hi) = (0., 200.);
        for _ in 0..40 {
            let d = (lo + hi) * 0.5;
            if fm_field_dbu(kw, height, d) > 60. {
                lo = d;
            } else {
                hi = d;
            }
        }
        near(hi, fcc, 1.);
        near(hi, fit, 1.);
        let mut prev = f64::MAX;
        for d in 1..220 {
            let field = fm_field_dbu(kw, height, f64::from(d));
            assert!(field <= prev);
            prev = field;
        }
        assert!(reach_km(Service::Fm, kw, height, 97100) > hi);
    }
}

#[test]
fn four_noaa_geometric_solar_elevations() {
    // Frozen NOAA Solar Calculator spreadsheet results from the repository's
    // native/viewer/web/sky.js equations, before its refraction correction.
    // UTC, latitude north, longitude east, geometric elevation in degrees.
    let cases = [
        (1_066_419_030, 39.742476, -105.1786, 39.87207), // 2003-10-17 19:30:30, NREL Colorado SPA example
        (1_718_884_800, 51.4779, 0.0, 61.95832),         // 2024-06-20 12:00:00, Greenwich
        (1_734_782_400, -33.8688, 151.2093, -26.65583),  // 2024-12-21 12:00:00, Sydney at night
        (921_952_800, 0.0, 0.0, 1.87847), // 1999-03-20 18:00:00, Gulf of Guinea at dusk
    ];
    for (utc, lat, lon, expected) in cases {
        near(
            Sun::at_utc(utc).elevation_deg(location(lat, lon)),
            expected,
            0.1,
        );
    }
}

#[test]
fn am_groundwave_and_midpath_night_skywave() {
    near(am_ground_dbu(1., 1000, 1.), 109.421, 0.005);
    assert!(am_ground_dbu(50., 1500, 100.) < am_ground_dbu(50., 600, 100.));
    assert!(am_ground_dbu(50., 1000, 700.) < 0.);
    near(am_sky_dbu(50., 700., 1.), 56.635, 0.01);
    near(
        am_sky_dbu(50., 700., 1.) - am_sky_dbu(50., 700., 0.5),
        6.0206,
        0.001,
    );
    assert!(am_sky_dbu(50., 120., 1.) < 0.);
    assert!(am_sky_dbu(50., 700., 0.) < 0.);
    assert!(reach_km(Service::Am, 50., 100., 1000) > 1000.);
    assert!(reach_km(Service::Am, 0.1, 100., 1000) < 300.);

    let sun = Sun::at_utc(1_718_884_800); // UTC noon, ±180° in darkness
    let (a, b) = (location(0., 175.), location(0., -175.));
    assert_eq!(sun.path_night(a, b), 1.);
    assert_eq!(sun.path_night(b, a), 1.);
    let rx = location(0., 85.);
    let tx = location(0., 115.);
    assert!(sun.elevation_deg(rx) > 0.);
    let dusk = sun.path_night(rx, tx);
    assert!(dusk > 0.4 && dusk < 1.);
    assert_eq!(dusk, sun.path_night(tx, rx));
    near(a.distance_km(b), 1111.95, 0.01);
    near(a.bearing_deg(b), 90., 1e-6);
}

#[test]
fn itu_p526_single_edge_loss() {
    // ITU-R P.526 single-edge approximation, including its lower branch.
    for (v, expected) in [
        (-2., 0.),
        (-0.78, 0.),
        (-0.5, 1.959),
        (0., 6.033),
        (0.5, 10.288),
        (1., 13.926),
        (2., 19.043),
        (5., 26.814),
    ] {
        near(knife_edge_db(v), expected, 0.001);
    }
}

#[test]
fn terrain_table_flat_hill_ridge_and_valley() {
    // Straight path to a 100 m transmitter 50 km away. Heights are relative
    // to the receiving antenna. The table describes excess loss above grazing.
    let terrain = |height, d| Horizon::from_dem(0., &[d], &[height; DIRECTIONS]).unwrap();
    let fm = |profile: Horizon, brg| profile.loss_db(Service::Fm, brg, 50., 100.);
    assert_eq!(fm(terrain(0., 1000.), 0.), 0.);
    near(fm(terrain(30., 1000.), 90.), 6., 1.);
    let ridge = terrain(300., 2000.);
    assert!((20.0..25.0).contains(&fm(ridge, 0.)));
    near(ridge.loss_db(Service::Am, 0., 50., 100.), 5., 1.);
    assert!(ridge.loss_db(Service::Wb, 0., 50., 100.) > fm(ridge, 0.));
    assert_eq!(ridge.loss_db(Service::Fm, 0., 1.999, 100.), 0.);
    let mut walls = [800.; DIRECTIONS];
    walls[0] = 0.;
    walls[8] = 0.;
    let valley = Horizon::from_dem(0., &[2000.], &walls).unwrap();
    assert_eq!(fm(valley, 0.), 0.);
    assert_eq!(fm(valley, 180.), 0.);
    assert!((20.0..35.0).contains(&fm(valley, 90.)));
}

#[test]
fn dem_curvature_missing_sectors_smoothing_and_north_wrap() {
    let mut heights = [[f64::NAN; 3]; DIRECTIONS];
    heights[15] = [100., 200., 1100.];
    heights[0] = [100., 350., 1100.];
    let flat = heights.as_flattened();
    let profile = Horizon::from_dem(100., &[100., 1000., 40000.], flat).unwrap();
    let west = profile.ridge(337.5).unwrap();
    near(west.angle_deg(), 5.7073, 0.001);
    assert_eq!(west.distance_m(), 1000.);
    let north = profile.ridge(0.).unwrap();
    assert_eq!(north.distance_m(), 1000.);
    near(
        profile.ridge(-11.25).unwrap().angle_deg(),
        (north.angle_deg() + west.angle_deg()) * 0.5,
        1e-9,
    );
    assert!(profile.ridge(90.).is_none());
    assert_eq!(profile.ridge(20.).unwrap(), north);
    // At 40 km the curvature drop is ~94.18 m. A level receiver would see
    // 1.432° without it. There is one good DEM sample in this sector.
    let far = Horizon::from_dem(100., &[40000.], &[1100.; DIRECTIONS]).unwrap();
    near(far.ridge(0.).unwrap().angle_deg(), 1.2973, 0.001);
    let mut smooth = profile;
    smooth.follow(&far, 1.5);
    near(
        smooth.ridge(0.).unwrap().angle_deg(),
        far.ridge(0.).unwrap().angle_deg()
            + (north.angle_deg() - far.ridge(0.).unwrap().angle_deg()) / std::f64::consts::E,
        1e-8,
    );
    assert!(Horizon::from_dem(0., &[], &[]).is_none());
    assert!(Horizon::from_dem(0., &[40001.], &[0.; 16]).is_none());
    assert!(Horizon::from_dem(0., &[1000., 999.], &[0.; 32]).is_none());
    assert!(Horizon::from_dem(0., &[1000.], &[0.; 15]).is_none());
}

const NOON: i64 = 1_718_884_800;
const MIDNIGHT: i64 = NOON + 43_200;
fn at_km(km: f64) -> Position {
    location(0., (km / 6371.0088).to_degrees())
}
fn station(id: u64, service: Service, khz: u32, km: f64, kw: f64) -> Station {
    Station {
        id,
        service,
        khz,
        position: at_km(km),
        kw,
        haat_m: 100.,
        playable: true,
    }
}
fn tick(km: f64, dt: f64) -> Tick<'static> {
    Tick {
        dt_s: dt,
        utc_seconds: NOON,
        utc_millis: 0,
        pose: Some(Pose {
            position: at_km(km),
            speed_mps: 10.,
        }),
        cover_fraction: 0.,
        horizon: None,
    }
}
fn tuner(stations: &[Station]) -> Tuner {
    let mut tuner = Tuner::new(123, Region::Americas);
    tuner.set_stations(stations).unwrap();
    tuner
}

#[test]
fn driving_away_blends_to_mono_then_static() {
    let s = station(17, Service::Fm, 97100, 0., 6.);
    let mut t = tuner(&[s]);
    let near = t.tick(tick(1., 0.25));
    assert_eq!((near.q, near.stereo, near.primary), (1., 1., Some(17)));
    let mut weak_stereo = false;
    let mut weak_mono = false;
    for km in 2..=100 {
        let out = t.tick(tick(f64::from(km), 0.25));
        assert!(!out.teleported);
        weak_stereo |= out.stereo > 0. && out.stereo < 1.;
        weak_mono |= out.q > 0. && out.stereo == 0.;
        if km == 100 {
            assert_eq!((out.q, out.primary, out.voices), (0., None, [None; 3]));
        }
    }
    assert!(weak_stereo && weak_mono);
}

#[test]
fn capture_requires_continuous_lead_by_the_same_station_then_crossfades() {
    let fm = |id, kw| station(id, Service::Fm, 97100, 0., kw);
    let mut t = tuner(&[fm(1, 50.), fm(2, 6.), fm(3, 6.)]);
    assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    // Change only powers at a fixed site. Both competing stations stay audible.
    t.set_stations(&[fm(3, 6.), fm(2, 50.), fm(1, 6.)]).unwrap();
    for _ in 0..5 {
        assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    }
    t.set_stations(&[fm(3, 50.), fm(2, 6.), fm(1, 6.)]).unwrap();
    for _ in 0..6 {
        assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    }
    // Momentary loss of the 3 dB margin resets the clock.
    t.set_stations(&[fm(3, 7.), fm(2, 6.), fm(1, 6.)]).unwrap();
    assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    t.set_stations(&[fm(3, 50.), fm(2, 6.), fm(1, 6.)]).unwrap();
    assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    assert_eq!(t.tick(tick(0., HOLD_S - 0.125)).primary, Some(1));
    let flip = t.tick(tick(0., 0.125));
    assert_eq!(flip.primary, Some(3));
    assert_eq!(flip.handoff_remaining_s, HANDOFF_S);
    let incoming = flip.voices[0].unwrap();
    let outgoing = flip.voices[1].unwrap();
    assert_eq!((incoming.id, outgoing.id), (3, 1));
    assert!(incoming.gain < incoming.target_gain && outgoing.gain > outgoing.target_gain);
    let halfway = t.tick(tick(0., HANDOFF_S / 2.));
    near(
        halfway.voices[0].unwrap().gain,
        (incoming.gain + incoming.target_gain) / 2.,
        1e-8,
    );
    assert_eq!(t.tick(tick(0., HANDOFF_S / 2.)).handoff_remaining_s, 0.);
}

#[test]
fn seek_scan_wrap_skip_silent_carriers_and_warm_next_channel() {
    let fm = |id, f| station(id, Service::Fm, f, 0., 6.);
    let mut carrier = fm(8, 97300);
    carrier.playable = false;
    let mut t = tuner(&[
        fm(3, 99900),
        fm(1, 87900),
        fm(2, 97100),
        carrier,
        station(7, Service::Fm, 97300, 0., 0.25),
        fm(9, 97200),
    ]);
    t.tick(tick(0., 0.));
    assert!(t.seek(true));
    assert_eq!(t.frequency_khz(), 99900);
    assert!(t.seek(true));
    assert_eq!(t.frequency_khz(), 87900);
    assert!(t.seek(false));
    assert_eq!(t.frequency_khz(), 99900);
    assert!(t.start_scan(false));
    let start = t.tick(tick(0., 0.25));
    assert_eq!(start.khz, 97100);
    let warm = start.voices[2].unwrap();
    assert_eq!((warm.id, warm.gain, warm.warm), (1, 0., true));
    for _ in 1..17 {
        assert_eq!(t.tick(tick(0., 0.25)).khz, 97100);
    }
    assert_eq!(SCAN_DWELL_S, 4.5);
    assert_eq!(t.tick(tick(0., 0.25)).khz, 87900);
    for _ in 0..18 {
        t.tick(tick(0., 0.25));
    }
    assert_eq!(t.frequency_khz(), 99900);
    t.tune(97300);
    let only_carrier = t.tick(tick(0., 0.25));
    assert!(!only_carrier.scanning);
    assert_eq!(only_carrier.primary, Some(8));
    assert!(only_carrier.voices[0].is_none());
    t.step(1);
    assert!(t.tick(tick(0., 0.25)).muted);
    assert!(!t.tick(tick(0., 0.25)).muted);
}

#[test]
fn auto_store_strength_then_frequency_across_banks_and_preset_recall() {
    let mut stations: Vec<_> = (0..14)
        .map(|i| station(i, Service::Fm, 87900 + i as u32 * 200, 0., (i + 1) as f64))
        .collect();
    stations.extend([
        station(100, Service::Am, 540, 0., 1.),
        station(101, Service::Wb, 162550, 0., 1.),
        station(102, Service::Fm, 87900, 0., 100.),
    ]);
    let mut t = tuner(&stations);
    t.tick(tick(0., 0.));
    assert!(t.auto_store());
    let expected_fm1 = [87900, 89700, 89900, 90100, 90300, 90500].map(Some);
    let expected_fm2 = [88500, 88700, 88900, 89100, 89300, 89500].map(Some);
    assert_eq!(t.presets()[0], expected_fm1);
    assert_eq!(t.presets()[1], expected_fm2);
    assert_eq!(t.presets()[2], [Some(540), None, None, None, None, None]);
    assert_eq!(t.presets()[3], [Some(162550), None, None, None, None, None]);
    assert!(t.recall(6));
    assert_eq!(t.frequency_khz(), 90500);
    t.set_band(Band::Fm2);
    assert!(t.recall(1));
    assert_eq!(t.frequency_khz(), 88500);
    t.tune(97100);
    assert!(t.store(1));
    t.tune(89900);
    assert!(t.recall(1));
    assert_eq!(t.frequency_khz(), 97100);
    assert!(!t.recall(0));
    assert!(!t.store(usize::MAX));
    stations.reverse();
    t.set_stations(&stations).unwrap();
    assert!(t.auto_store());
    assert_eq!(t.presets()[0], expected_fm1);
    assert_eq!(t.presets()[1], expected_fm2);
}

#[test]
fn regional_grids_and_manual_step_wrap() {
    for (region, band, low, high, step) in [
        (Region::Americas, Band::Fm1, 87900, 107900, 200),
        (Region::Japan, Band::Fm2, 76000, 95000, 100),
        (Region::World, Band::Fm1, 87500, 108000, 100),
        (Region::Americas, Band::Am, 530, 1700, 10),
        (Region::World, Band::Am, 531, 1602, 9),
        (Region::Japan, Band::Wb, 162400, 162550, 25),
    ] {
        let mut t = Tuner::new(1, region);
        t.set_band(band);
        t.tune(u32::MAX);
        assert_eq!(t.frequency_khz(), high);
        t.step(1);
        assert_eq!(t.frequency_khz(), low);
        t.step(1);
        assert_eq!(t.frequency_khz(), low + step);
        t.step(-2);
        assert_eq!(t.frequency_khz(), high);
        t.step(i32::MIN);
        assert!((low..=high).contains(&t.frequency_khz()));
    }
}

#[test]
fn overpass_and_tunnel_distance_loss_then_recovery() {
    let mut cover = Cover::default();
    cover.update(0.5, 20., 1.);
    assert_eq!(cover.tunnel_m(), 0.);
    near(cover.loss_db(Service::Fm), 3.5, 1e-9);
    cover.update(1., 20., 3.);
    assert_eq!(cover.tunnel_m(), 60.);
    near(cover.loss_db(Service::Fm), 31., 1e-9);
    near(cover.loss_db(Service::Am), 43.4, 1e-9);
    cover.update(1., 0., 2.);
    assert_eq!(cover.tunnel_m(), 60.);
    cover.update(1., 20., 60.);
    near(cover.loss_db(Service::Wb), 55., 1e-9);
    cover.update(0., 0., 0.35);
    near(cover.tunnel_m(), 120. / std::f64::consts::E, 1e-8);
    cover.update(0., 0., 3.);
    assert_eq!(cover.tunnel_m(), 0.);

    let mut t = tuner(&[station(1, Service::Fm, 97100, 45., 6.)]);
    let outside = t.tick(tick(0., 0.)).q;
    assert!(outside > 0.);
    let mut out = t.tick(tick(0., 0.));
    for _ in 0..24 {
        out = t.tick(Tick {
            cover_fraction: 1.,
            ..tick(0., 0.25)
        });
    }
    assert_eq!((out.tunnel_m, out.q), (60., 0.));
    for _ in 0..12 {
        out = t.tick(tick(0., 0.25));
    }
    assert_eq!(out.q, outside);
}

#[test]
fn nighttime_ou_repeatable_per_seed_and_teleport_restarts_it() {
    let s = station(65, Service::Am, 1000, 700., 40.);
    let make = |seed| {
        let mut t = Tuner::new(seed, Region::Americas);
        t.set_stations(&[s]).unwrap();
        t.set_band(Band::Am);
        t
    };
    let mut a = make(123);
    let mut b = make(123);
    let mut c = make(124);
    assert_eq!(a.tick(tick(0., 0.)).q, 0.);
    let night = |km, dt, step: i64| Tick {
        utc_seconds: MIDNIGHT + step / 4,
        utc_millis: (step % 4 * 250) as u16,
        ..tick(km, dt)
    };
    b.tick(tick(0., 0.));
    c.tick(tick(0., 0.));
    let mut diverged = false;
    let mut varied = false;
    let mut prev = 0.;
    for step in 0..40 {
        let r = a.tick(night(0., 0.25, step));
        assert_eq!(r, b.tick(night(0., 0.25, step)));
        diverged |= r.q != c.tick(night(0., 0.25, step)).q;
        varied |= prev > 0. && r.q != prev;
        assert_eq!(r.stereo, 0.);
        prev = r.q;
    }
    assert!(diverged && varied);
    let jumped = a.tick(night(3., 0.25, 40));
    let mut fresh = make(123);
    let clean = fresh.tick(night(3., 0., 40));
    assert!(jumped.teleported && jumped.burst && jumped.q > 0.);
    assert_eq!(jumped.q, clean.q);
    for step in 41..51 {
        assert_eq!(
            a.tick(night(3., 0.25, step)),
            fresh.tick(night(3., 0.25, step))
        );
    }
}

#[test]
fn sky_fading_is_identical_at_30_and_60_ticks_per_game_second() {
    let samples = |fps: i64| {
        let mut tuner = tuner(&[station(65, Service::Am, 1000, 700., 40.)]);
        tuner.set_band(Band::Am);
        let mut quality = Vec::new();
        for frame in 0..=70 * fps {
            let rx = tuner.tick(Tick {
                utc_seconds: MIDNIGHT + frame / fps,
                utc_millis: (frame % fps * 1000 / fps) as u16,
                ..tick(0., 1. / fps as f64)
            });
            if frame % (fps / 30) == 0 {
                quality.push(rx.q);
            }
        }
        quality
    };
    let slow = samples(30);
    assert!(slow.windows(2).any(|p| p[0] != p[1]));
    assert_eq!(slow, samples(60));
}

#[test]
fn teleport_drops_old_ridges_tunnel_capture_and_stale_voices() {
    let s = station(1, Service::Fm, 97100, 45., 6.);
    let mut t = tuner(&[s]);
    let wall = Horizon([Ridge::new(30., 1000.); 16]);
    t.tick(Tick {
        horizon: Some(&wall),
        ..tick(0., 0.)
    });
    for _ in 0..10 {
        t.tick(Tick {
            cover_fraction: 1.,
            ..tick(0., 0.25)
        });
    }
    let jump = t.tick(tick(3., 0.25));
    let clean = tuner(&[s]).tick(tick(3., 0.));
    assert!(jump.teleported && jump.burst && jump.q > 0.);
    assert_eq!(
        (jump.q, jump.tunnel_m, jump.voices),
        (clean.q, 0., clean.voices)
    );
    let mut gap = || {
        t.tick(Tick {
            pose: None,
            ..tick(0., 0.25)
        })
    };
    for _ in 0..12 {
        assert_eq!(gap().primary, Some(1));
    }
    let stale = gap();
    assert!(stale.muted && stale.voices == [None; 3] && stale.primary.is_none());
    let far = t.tick(tick(500., 0.25));
    assert!(far.teleported && far.burst && far.primary.is_none() && far.voices == [None; 3]);
}

#[test]
fn malformed_and_extreme_inputs_are_bounded_and_finite() {
    let s = station(1, Service::Fm, 97100, 0., 6.);
    let mut t = tuner(&[s]);
    assert_eq!(t.set_stations(&[s, s]), Err(CatalogueError::DuplicateId));
    assert_eq!(
        t.set_stations(&vec![s; MAX_STATIONS + 1]),
        Err(CatalogueError::TooManyStations)
    );
    assert_eq!(t.tick(tick(0., 0.)).primary, Some(1));
    for bad in [
        f64::NAN,
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::MAX,
        -f64::MAX,
    ] {
        assert!(Position::new(bad, 0.).is_none());
        assert!(Position::new(0., bad).is_none());
        assert!(fm_field_dbu(bad, bad, bad).is_finite());
        assert!(am_ground_dbu(bad, u32::MAX, bad).is_finite());
        assert!(am_sky_dbu(bad, bad, bad).is_finite());
        assert!(quality(Service::Am, bad, bad).is_finite());
        let out = t.tick(Tick {
            dt_s: bad,
            utc_seconds: i64::MAX,
            cover_fraction: bad,
            ..tick(0., 0.)
        });
        assert!(out.q.is_finite() && out.stereo.is_finite() && out.night.is_finite());
        assert!(knife_edge_db(bad).is_finite());
    }
    let p = at_km(0.);
    assert_eq!(shadow_db(99, p, 1.), 0.);
    let shade = shadow_db(99, p, 100.);
    assert_eq!(shade, shadow_db(99, p, 100.));
    assert!(shade != shadow_db(100, p, 100.) && shade.abs() <= 8.);
}

#[test]
fn third_rising_carrier_warms_and_catalogue_removal_releases_slots() {
    let fm = |id, kw| station(id, Service::Fm, 97100, 0., kw);
    let mut t = tuner(&[fm(1, 100.), fm(2, 50.), fm(3, 1.)]);
    let first = t.tick(tick(0., 0.25));
    assert_eq!(first.voices[0].unwrap().id, 1);
    assert_eq!(first.voices[1].unwrap().id, 2);
    assert!(first.voices[2].is_none());
    t.set_stations(&[fm(1, 100.), fm(2, 50.), fm(3, 6.)])
        .unwrap();
    let warm = t.tick(tick(0., 0.25)).voices[2].unwrap();
    assert_eq!((warm.id, warm.gain, warm.warm), (3, 0., true));
    // New directory drops both audible IDs. The synth must never be asked
    // to resolve a retired ID while ramping from the old directory.
    t.set_stations(&[fm(3, 6.)]).unwrap();
    let after = t.tick(tick(0., 0.25));
    assert_eq!(after.primary, Some(3));
    assert_eq!(after.handoff_remaining_s, 0.);
    assert!(after.voices.iter().flatten().all(|v| v.id == 3));
}

#[test]
fn am_cochannel_beat_and_weather_band_mono() {
    let mut t = tuner(&[
        station(100, Service::Am, 1000, 0., 5.),
        station(101, Service::Am, 1000, 0., 4.),
        station(40, Service::Wb, 162400, 0., 1.),
        station(55, Service::Wb, 162550, 0., 1.),
    ]);
    t.set_band(Band::Am);
    let am = t.tick(tick(0., 0.25));
    assert!(am.burst && am.het > 0. && am.voices[1].is_some());
    assert_eq!(am.het_hz, 301);
    assert_eq!(am.stereo, 0.);
    t.set_band(Band::Wb);
    assert!(t.seek(true));
    let wx = t.tick(tick(0., 0.25));
    assert_eq!(
        (wx.khz, wx.primary, wx.q, wx.stereo),
        (162400, Some(40), 1., 0.)
    );
    assert_eq!((wx.het, wx.het_hz), (0., 0));
}

#[test]
fn leap_between_audible_transmitters_abandons_capture_hold() {
    let mut t = tuner(&[
        station(1, Service::Fm, 97100, 0., 6.),
        station(2, Service::Fm, 97100, 8., 6.),
    ]);
    assert_eq!(t.tick(tick(0., 0.25)).primary, Some(1));
    let jumped = t.tick(tick(8., 0.25));
    assert!(jumped.teleported && jumped.burst);
    assert_eq!(jumped.primary, Some(2));
    assert_eq!(jumped.handoff_remaining_s, 0.);
}

#[cfg(feature = "db")]
#[test]
#[ignore = "local release timing for an eight-carrier night-time AM channel"]
fn capped_channel_tick_timing() {
    use radio::db::build::MAX_COCHANNEL;
    use std::time::Instant;
    let stations: Vec<_> = (0..MAX_COCHANNEL)
        .map(|i| station(i as u64, Service::Am, 1000, 700. + i as f64, 40.))
        .collect();
    let mut t = tuner(&stations);
    t.set_band(Band::Am);
    let mut samples = Vec::new();
    for step in 0..4096 {
        let input = Tick {
            utc_seconds: MIDNIGHT + step / 4,
            utc_millis: (step % 4 * 250) as u16,
            ..tick(0., 0.25)
        };
        let start = Instant::now();
        std::hint::black_box(t.tick(input));
        samples.push(start.elapsed());
    }
    samples.sort_unstable();
    println!(
        "{MAX_COCHANNEL} AM carriers over {} ticks, median {:?}, p99 {:?}, max {:?}",
        samples.len(),
        samples[samples.len() / 2],
        samples[samples.len() * 99 / 100],
        samples.last().unwrap()
    );
}
