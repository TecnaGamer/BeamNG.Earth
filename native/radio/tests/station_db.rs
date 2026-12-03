#![cfg(feature = "db")]

use radio::db::build::*;
use radio::db::region::{Region, WX_KHZ};
use radio::propagation::{Position, Service};
use radio::sources::{
    fcc, icecast, iheart, nwr, radiogarden, rb, streamtheworld, tunein, wikidata, Band,
    Coordinates, Frequency,
};
use radio::tuner::{Pose, Tick, Tuner};
use std::collections::BTreeSet;

const HERE: Coordinates = Coordinates {
    lat: 39.3,
    lon: -76.6,
};

fn licence(id: u32, call: &str, mhz: f64) -> fcc::Licence {
    fcc::Licence {
        call: call.into(),
        facility_id: Some(id),
        frequency: Frequency::FmMhz(mhz),
        service: "FM".into(),
        class: "B".into(),
        status: "LIC".into(),
        city: "Mill Bay".into(),
        state: "MD".into(),
        country: "US".into(),
        coordinates: HERE,
        power_kw: Some(6.0),
        haat_m: Some(100.0),
        hours: String::new(),
    }
}

fn stream(id: u32, name: &str, site: Option<Coordinates>) -> rb::Station {
    rb::Station {
        stationuuid: format!("12345678-aaaa-bbbb-cccc-{id:012x}"),
        name: name.into(),
        url_resolved: None,
        url: Some(format!("https://audio.example/{id}")),
        coordinates: site,
        country: String::new(),
        countrycode: String::new(),
        state: String::new(),
        tags: String::new(),
        codec: String::new(),
        bitrate_kbps: None,
    }
}

fn built(rows: &BuildInputs<'_>) -> RadioDb {
    build_db(rows, HERE, Region::Americas, MAX_STATIONS).unwrap()
}
fn keys(st: &Station) -> Vec<&str> {
    st.aliases.iter().map(|k| k.as_str()).collect()
}

#[test]
fn frequency_and_location_match_a_licence_and_duplicates_merge() {
    let fcc = [licence(900001, "WTEST-FM", 91.5)];
    let mut r = stream(9, "wtest-fm 91.5 Live", Some(HERE));
    r.url_resolved = Some("https://relay.example/fm".into());
    let rb = [
        r.clone(),
        r,
        stream(10, "The WTEST Service 91.5", Some(HERE)),
    ];
    let db = built(&BuildInputs {
        fcc: &fcc,
        rb: &rb,
        ..Default::default()
    });
    let [s] = db.stations.as_slice() else {
        panic!("expected one transmitter")
    };
    assert_eq!(s.key.as_str(), "fcc:900001");
    assert_eq!(s.rf.id, 0x19328ea7e75224fd); // SHA-256("fcc:900001"), big endian
    assert_eq!(
        (
            s.call.as_str(),
            s.city.as_str(),
            s.rf.khz,
            s.rf.kw,
            s.rf.haat_m
        ),
        ("WTEST", "Mill Bay", 91500, 6.0, 100.0)
    );
    assert!(s.rf.playable);
    assert_eq!(
        s.urls,
        [
            "https://relay.example/fm",
            "https://audio.example/10",
            "https://audio.example/9"
        ]
    );
    assert_eq!(keys(s).len(), 2);
    assert!(keys(s).contains(&"rb:12345678-aaaa-bbbb-cccc-000000000009"));
}

#[test]
fn directory_label_naming_kvod_stays_on_an_unlicensed_channel() {
    let fcc = fcc::parse(include_bytes!("fixtures/sources/fmq.txt"), Band::Fm).unwrap();
    let kvod = &fcc[0];
    let rb = [stream(1, "KVOD Live", None)];
    let db = build_db(
        &BuildInputs {
            fcc: std::slice::from_ref(kvod),
            rb: &rb,
            ..Default::default()
        },
        kvod.coordinates,
        Region::Americas,
        MAX_STATIONS,
    )
    .unwrap();
    let [licensed, directory] = db.stations.as_slice() else {
        panic!("expected two entries")
    };
    assert_eq!(licensed.key.as_str(), "fcc:83535");
    assert!(licensed.urls.is_empty() && licensed.aliases.is_empty() && !licensed.rf.playable);
    assert_eq!(
        directory.key.as_str(),
        "rb:12345678-aaaa-bbbb-cccc-000000000001"
    );
    assert_eq!(directory.urls, ["https://audio.example/1"]);
    assert_ne!(directory.rf.khz, licensed.rf.khz);
}

#[test]
fn only_the_p963_url_can_attach_without_location_and_frequency() {
    let fcc = [licence(1, "WTEST", 91.5)];
    let wd = wikidata::parse(include_bytes!("fixtures/sources/wikidata.json")).unwrap();
    let mut row = stream(1, "WTEST Live", None);
    row.url = wd[0].stream.clone();
    row.url_resolved = Some("https://other.example/live".into());
    let db = built(&BuildInputs {
        fcc: &fcc,
        wikidata: &wd,
        rb: &[row],
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 1);
    assert_eq!(db.stations[0].urls, ["https://relay.example/wtest"]);
    assert!(keys(&db.stations[0]).contains(&"rb:12345678-aaaa-bbbb-cccc-000000000001"));
}

#[test]
fn duplicate_directory_key_cannot_lend_evidence_to_another_url() {
    let fcc = [licence(1, "WTEST", 91.5)];
    let good = stream(1, "WTEST 91.5", Some(HERE));
    let mut bad = stream(1, "WTEST", None);
    bad.url_resolved = Some("https://other.example/live".into());
    let db = built(&BuildInputs {
        fcc: &fcc,
        rb: &[bad, good],
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 1);
    assert_eq!(db.stations[0].urls, ["https://audio.example/1"]);
}

#[test]
fn frequency_index_finds_a_nearby_tower_across_the_date_line() {
    let mut tx = licence(1, "KLOCAL", 91.5);
    tx.coordinates = Coordinates {
        lat: 65.,
        lon: 179.9,
    };
    let centre = Coordinates {
        lat: 65.,
        lon: -179.9,
    };
    let db = build_db(
        &BuildInputs {
            fcc: &[tx],
            rb: &[stream(1, "Local 91.5", Some(centre))],
            ..Default::default()
        },
        centre,
        Region::Americas,
        MAX_STATIONS,
    )
    .unwrap();
    assert_eq!(db.stations.len(), 1);
    assert_eq!(db.stations[0].urls, ["https://audio.example/1"]);
}

#[test]
fn matching_call_and_frequency_outside_licensed_reach_stay_separate() {
    let mut tx = licence(1, "WTEST", 91.5);
    tx.power_kw = Some(0.001);
    tx.haat_m = Some(10.0);
    let rb = [stream(
        1,
        "WTEST 91.5",
        Some(Coordinates {
            lat: HERE.lat + 0.2,
            ..HERE
        }),
    )];
    let db = built(&BuildInputs {
        fcc: &[tx],
        rb: &rb,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 2);
    assert!(db.stations[0].urls.is_empty());
}

#[test]
fn same_frequency_directory_rows_preserve_the_licensed_catalogue() {
    let fcc = [licence(1, "WLOCAL", 91.5)];
    let rb: Vec<_> = (1..=2048)
        .map(|id| stream(id, &format!("Brand {id} 97.1"), Some(HERE)))
        .collect();
    let db = built(&BuildInputs {
        fcc: &fcc,
        rb: &rb,
        ..Default::default()
    });
    assert_eq!(
        db.stations.len(),
        Region::Americas.grid(Service::Fm).channels() as usize
    );
    assert_eq!(db.stations[0].key.as_str(), "fcc:1");
    assert!(db.stations[0].urls.is_empty());
}

#[test]
fn dense_frequency_buckets_preserve_nearest_carriers_and_decline_ambiguous_matches() {
    let mut fcc: Vec<_> = (1..=96)
        .map(|id| {
            let mut row = licence(id, &format!("K{id}"), 97.1);
            row.coordinates.lat += f64::from(96 - id) * 0.00001;
            row
        })
        .collect();
    let rb = [stream(1, "97.1 Music", Some(HERE))];
    let run = |fcc: &[_]| {
        built(&BuildInputs {
            fcc,
            rb: &rb,
            ..Default::default()
        })
    };
    let db = run(&fcc);
    assert_eq!(db.stations.len(), MAX_COCHANNEL + 1);
    let carriers = &db.stations[..MAX_COCHANNEL];
    assert!(carriers
        .iter()
        .all(|s| s.rf.khz == 97100 && s.urls.is_empty()));
    assert_eq!(carriers[0].key.as_str(), "fcc:89");
    assert_eq!(carriers[MAX_COCHANNEL - 1].key.as_str(), "fcc:96");
    fcc.reverse();
    assert_eq!(
        serde_json::to_vec(&db).unwrap(),
        serde_json::to_vec(&run(&fcc)).unwrap()
    );
}

#[test]
fn frequency_and_distance_choose_the_local_tower_and_calls_disambiguate_bands() {
    let local = licence(1, "WLOCAL", 91.5);
    let mut remote = licence(2, "WDIST", 91.5);
    remote.coordinates.lon += 0.7;
    let mut am = licence(3, "WLOCAL", 91.5);
    am.frequency = Frequency::AmKhz(770.0);
    let rows = [local, remote, am];
    let mut from_tags = stream(4, "Other Brand", Some(HERE));
    from_tags.tags = "local,jazz,91.5fm".into();
    let streams = [
        from_tags,
        stream(1, "91,5 River Radio", Some(HERE)),
        stream(2, "WLOCAL AM 770", Some(HERE)),
        stream(3, "91.5 No known site", None),
    ];
    let db = built(&BuildInputs {
        fcc: &rows,
        rb: &streams,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 3);
    assert_eq!(
        db.stations[0].urls,
        ["https://audio.example/1", "https://audio.example/4"]
    );
    assert!(db.stations[1].urls.is_empty());
    assert_eq!(
        (db.stations[2].rf.service, db.stations[2].rf.khz),
        (Service::Am, 770)
    );
    assert_eq!(db.stations[2].urls, ["https://audio.example/2"]);
}

#[test]
fn brand_only_stream_cannot_attach_to_a_licence_and_conflicting_call_stays_separate() {
    let fcc = [licence(1, "WTEST-FM", 91.5)];
    let rb = [
        stream(1, "WTEST Night Shift 91.5 FM", Some(HERE)),
        stream(2, "KSEP-FM 91.5", Some(HERE)),
    ];
    let ice = icecast::parse(include_bytes!("fixtures/sources/yp.xml")).unwrap();
    let db = built(&BuildInputs {
        fcc: &fcc,
        rb: &rb,
        icecast: &ice,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 2);
    assert_eq!(keys(&db.stations[0]).len(), 1);
    assert_eq!(db.stations[0].urls, ["https://audio.example/1"]);
    assert_eq!(db.stations[1].call, "KSEP");
    assert_ne!(db.stations[1].rf.khz, 91500);
}

#[test]
fn canonical_facility_fallback_and_wikidata_enrichment_require_evidence_for_each_alias() {
    let mut original = licence(900001, "WTEST-FM", 91.5);
    let mut fallback = original.clone();
    fallback.facility_id = None;
    original.haat_m = Some(92.0);
    let fcc = [original, fallback];
    let wd = wikidata::parse(include_bytes!("fixtures/sources/wikidata.json")).unwrap();
    let mut ih = iheart::parse(include_bytes!("fixtures/sources/iheart.json")).unwrap();
    ih[0].frequency = Frequency::FmMhz(91.5);
    let mut rg =
        radiogarden::parse_channels(include_bytes!("fixtures/sources/channels.json")).unwrap();
    rg.truncate(1);
    let place = radiogarden::Place {
        id: "place".into(),
        title: "Mill Bay".into(),
        country: "US".into(),
        coordinates: HERE,
        size: Some(u32::MAX),
    };
    let garden = [GardenChannel {
        place: &place,
        channel: &rg[0],
    }];
    let mut ti = tunein::parse(include_bytes!("fixtures/sources/tunein.opml")).unwrap();
    ti[0].text = "Night Shift".into();
    let ice = icecast::parse(include_bytes!("fixtures/sources/yp.xml")).unwrap();
    let probe = streamtheworld::parse(include_bytes!("fixtures/sources/mount.http")).unwrap();
    let mounts = [MountProbe {
        mount: "WTESTFMAAC",
        call: "WTEST",
        band: Band::Fm,
        probe: &probe,
    }];
    let rb = [stream(1, "WTEST Night Shift 91.5", Some(HERE))];
    let town = [Town {
        name: "Mill Bay",
        state: "NY",
        coordinates: HERE,
        population: 15_000,
    }];
    let db = built(&BuildInputs {
        fcc: &fcc,
        wikidata: &wd,
        rb: &rb,
        iheart: &ih,
        garden: &garden,
        tunein: &ti,
        icecast: &ice,
        mounts: &mounts,
        towns: &town,
        ..Default::default()
    });
    let s = &db.stations[0];
    assert_eq!(s.key.as_str(), "fcc:900001");
    assert_eq!(
        keys(s),
        [
            "fcc:WTEST-FM",
            "iheart:345",
            "rb:12345678-aaaa-bbbb-cccc-000000000001",
            "wd:Q7959306"
        ]
    );
    // The other directories may merge under their own keys.
    for key in [
        "ice:fd544419c0d8bd4d",
        "rg:ch_1",
        "stw:WTESTFMAAC",
        "tunein:s123",
    ] {
        assert!(db.stations[1..]
            .iter()
            .any(|entry| entry.key.as_str() == key || keys(entry).contains(&key)));
    }
    assert_eq!(s.urls.len(), MAX_URLS);
    assert_eq!(s.name, "Example FM"); // Wikidata's label enriches the licence
    assert_eq!((s.rf.khz, s.rf.haat_m), (91500, 92.0));
    assert!(s.urls.iter().any(|s| s == "https://relay.example/wtest")); // P963
}

#[test]
fn wd_supplies_site_frequency_and_canonical_key_by_name_without_a_licence() {
    let mut wd = wikidata::parse(include_bytes!("fixtures/sources/wikidata.json")).unwrap();
    wd[0].stream = None;
    let rb = [stream(1, "EXAMPLE fm", None)];
    let db = built(&BuildInputs {
        wikidata: &wd,
        rb: &rb,
        ..Default::default()
    });
    let [s] = db.stations.as_slice() else {
        panic!("expected one Wikidata station")
    };
    assert_eq!(s.key.as_str(), "wd:Q7959306");
    assert_eq!((s.rf.khz, s.call.as_str()), (91500, "WTEST"));
    assert_eq!(s.urls, ["https://audio.example/1"]);
    assert_eq!(
        s.rf.position
            .distance_km(Position::new(HERE.lat, HERE.lon).unwrap()),
        0.0
    );
}

#[test]
fn tuner_receives_strong_silent_cochannel_and_seek_skips_it() {
    let mut strong = licence(2, "WSIL", 97.3);
    strong.power_kw = Some(50.0);
    let mut weak = licence(3, "WLOW", 97.3);
    weak.power_kw = Some(0.1);
    let rows = [
        licence(1, "WFIRST", 97.1),
        strong,
        weak,
        licence(4, "WNEXT", 97.5),
    ];
    let rb = [
        stream(1, "WFIRST 97.1", Some(HERE)),
        stream(3, "WLOW 97.3", Some(HERE)),
        stream(4, "WNEXT 97.5", Some(HERE)),
    ];
    let db = built(&BuildInputs {
        fcc: &rows,
        rb: &rb,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 4);
    let silent = &db.stations[1];
    assert!(silent.urls.is_empty() && !silent.rf.playable);
    let mut t = Tuner::new(1, Region::Americas);
    t.set_stations(&db.stations.iter().map(|s| s.rf).collect::<Vec<_>>())
        .unwrap();
    let tick = || Tick {
        dt_s: 0.25,
        utc_seconds: 1_700_000_000,
        utc_millis: 0,
        pose: Some(Pose {
            position: Position::new(HERE.lat, HERE.lon).unwrap(),
            speed_mps: 0.0,
        }),
        cover_fraction: 0.0,
        horizon: None,
    };
    t.tune(97300);
    let heard = t.tick(tick());
    assert_eq!(heard.primary, Some(silent.rf.id));
    assert!(heard.voices[0].is_none());
    t.tune(97100);
    assert!(t.seek(true));
    assert_eq!(t.frequency_khz(), 97500);
}

#[test]
fn crowded_grid_exhausts_without_collisions_and_honours_reported_channels() {
    let fcc = [licence(8, "WLIC", 87.9)];
    let mut rb: Vec<_> = (1..120)
        .map(|id| stream(id, &format!("Music {id}"), Some(HERE)))
        .collect();
    rb.push(stream(120, "88.1 Sunrise", Some(HERE)));
    let db = built(&BuildInputs {
        fcc: &fcc,
        rb: &rb,
        ..Default::default()
    });
    let grid = Region::Americas.grid(Service::Fm);
    let used: BTreeSet<_> = db.stations.iter().map(|s| s.rf.khz).collect();
    assert_eq!(db.stations.len(), grid.channels() as usize);
    assert_eq!(used, grid.frequencies().collect());
    assert_eq!(
        db.stations
            .iter()
            .find(|s| s.name.contains("Sunrise"))
            .unwrap()
            .rf
            .khz,
        88100
    );
}

#[test]
fn wx_channels_and_non_american_fm_and_am_assignments_follow_the_receiver_grid() {
    let rows = nwr::parse(include_bytes!("fixtures/sources/nwr.js")).unwrap();
    let rb = [
        stream(1, "NOAA KEC83", None),
        stream(2, "FM Harbour", Some(HERE)),
        stream(3, "AM Harbour", Some(HERE)),
    ];
    for reg in [Region::Americas, Region::World, Region::Japan] {
        let db = build_db(
            &BuildInputs {
                rb: &rb,
                nwr: &rows,
                ..Default::default()
            },
            HERE,
            reg,
            10,
        )
        .unwrap();
        assert_eq!(db.stations.len(), 3);
        for s in &db.stations {
            assert!(reg.grid(s.rf.service).contains(s.rf.khz));
            assert!(s.rf.playable);
        }
        let wb = db
            .stations
            .iter()
            .find(|s| s.rf.service == Service::Wb)
            .unwrap();
        assert_eq!(wb.rf.khz, WX_KHZ[1]);
        assert!(keys(wb).contains(&"nwr:KEC83"));
    }
    assert_eq!(Region::Japan.grid(Service::Fm).first(), 76000);
    assert_eq!(Region::World.grid(Service::Fm).first(), 87500);
    assert_eq!(Region::World.grid(Service::Am).step(531, 1), 540);
    assert_eq!(Region::Americas.grid(Service::Am).step(530, 1), 540);
}

#[test]
fn population_sets_estimated_reach_and_garden_size_is_ignored() {
    let mut place = radiogarden::Place {
        id: "p".into(),
        title: "Dock".into(),
        country: "".into(),
        coordinates: HERE,
        size: Some(0),
    };
    let ch = radiogarden::Channel {
        id: "dock".into(),
        title: "Port Radio".into(),
        website: Some("https://website.example/".into()),
    };
    let run = |p: &radiogarden::Place, pop| {
        let towns = [Town {
            name: "Dock",
            state: "",
            coordinates: HERE,
            population: pop,
        }];
        built(&BuildInputs {
            garden: &[GardenChannel {
                place: p,
                channel: &ch,
            }],
            towns: &towns,
            ..Default::default()
        })
    };
    let small = run(&place, 900);
    place.size = Some(9999);
    assert_eq!(
        serde_json::to_vec(&small).unwrap(),
        serde_json::to_vec(&run(&place, 900)).unwrap()
    );
    let large = run(&place, 900_000);
    assert!(large.stations[0].reach_m > small.stations[0].reach_m);
    assert!(large.stations[0].rf.kw > small.stations[0].rf.kw);
    assert_eq!(
        small.stations[0].urls,
        ["https://radio.garden/api/ara/content/listen/dock/channel.mp3"]
    );
}

#[test]
fn invalid_stream_targets_and_unlocated_global_rows_cannot_create_local_stations() {
    let rows = [licence(1, "WTEST", 91.5)];
    let mut rb = [stream(1, "WTEST", None), stream(2, "Unlocated", None)];
    rb[0].url = Some("http://127.1/private".into());
    let probe = streamtheworld::Probe {
        status: 302,
        location: Some("file:///bad".into()),
    };
    let mounts = [MountProbe {
        mount: "WTESTFM",
        call: "WTEST",
        band: Band::Fm,
        probe: &probe,
    }];
    let db = built(&BuildInputs {
        fcc: &rows,
        rb: &rb,
        mounts: &mounts,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 1);
    assert!(db.stations[0].urls.is_empty());
    // The https mount's redirect to plain http is a downgrade: the mount is dropped (and counted).
    let downgrade = streamtheworld::Probe {
        status: 302,
        location: Some("http://example.com/stream".into()),
    };
    let mounts_down = [MountProbe {
        probe: &downgrade,
        ..mounts[0]
    }];
    let db = built(&BuildInputs {
        fcc: &rows,
        mounts: &mounts_down,
        ..Default::default()
    });
    assert_eq!(db.stations.len(), 1);
    let ok = streamtheworld::Probe {
        status: 302,
        location: Some("/relative".into()),
    };
    let mounts = [MountProbe {
        probe: &ok,
        ..mounts[0]
    }];
    let db = built(&BuildInputs {
        fcc: &rows,
        mounts: &mounts,
        ..Default::default()
    });
    assert!(db.stations[0].urls.is_empty());
    assert_eq!(db.stations[1].key.as_str(), "stw:WTESTFM");
    assert_eq!(
        db.stations[1].urls,
        ["https://playerservices.streamtheworld.com/api/livestream-redirect/WTESTFM"]
    );
}

fn shuffle<T>(slice: &mut [T], mut state: u64) {
    for i in (1..slice.len()).rev() {
        state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
        slice.swap(i, ((state >> 32) as usize) % (i + 1));
    }
}

#[test]
fn permuting_cells_conflicting_same_key_rows_and_towns_preserves_serialized_bytes() {
    let mut fcc = vec![
        licence(11, "WONE", 91.5),
        licence(21, "WTWO", 97.3),
        licence(12, "WONE", 99.5),
    ];
    let mut rb: Vec<_> = (1..25)
        .map(|id| stream(id, &format!("Harbour {id}"), Some(HERE)))
        .collect();
    let mut dupe = stream(2, "Harbour Two", None);
    dupe.url = Some("https://alternate.example/2".into());
    rb.extend([dupe, stream(200, "WONE-FM 91.5", None)]);
    let mut wd = wikidata::parse(include_bytes!("fixtures/sources/wikidata.json")).unwrap();
    let mut dupe = wd[0].clone();
    dupe.stream = Some("https://alternate.example/q".into());
    wd.push(dupe);
    let mut towns = [
        Town {
            name: "South",
            state: "MD",
            coordinates: HERE,
            population: 901,
        },
        Town {
            name: "North",
            state: "MD",
            coordinates: HERE,
            population: 90_000,
        },
    ];
    let bytes = |fcc: &[_], rb: &[_], wd: &[_], towns: &[_]| {
        serde_json::to_vec(&built(&BuildInputs {
            fcc,
            rb,
            wikidata: wd,
            towns,
            ..Default::default()
        }))
        .unwrap()
    };
    let expected = bytes(&fcc, &rb, &wd, &towns);
    let wire: serde_json::Value = serde_json::from_slice(&expected).unwrap();
    assert_eq!(wire["format"], RADIO_DB_FORMAT);
    assert!(wire["stations"].as_array().unwrap().len() > 20);
    for seed in 0..16 {
        shuffle(&mut rb, seed);
        shuffle(&mut fcc, seed);
        shuffle(&mut wd, seed);
        shuffle(&mut towns, seed);
        assert_eq!(bytes(&fcc, &rb, &wd, &towns), expected);
    }
}

#[test]
fn reach_operating_status_and_count_caps_apply_before_serialization() {
    let mut far = licence(5, "WFAR", 93.5);
    far.coordinates.lon += 20.0;
    let mut cp = licence(6, "WCP", 93.3);
    cp.status = "CP".into();
    let mut distant = licence(1, "WDIST", 97.5);
    distant.coordinates.lon += 0.1;
    let rows = [far, cp, distant, licence(2, "WNEAR", 91.5)];
    let inputs = BuildInputs {
        fcc: &rows,
        ..Default::default()
    };
    assert_eq!(built(&inputs).stations.len(), 2);
    let db = build_db(&inputs, HERE, Region::Americas, 1).unwrap();
    assert_eq!(db.stations[0].key.as_str(), "fcc:2");
    assert!(build_db(&inputs, HERE, Region::Americas, 0)
        .unwrap()
        .stations
        .is_empty());
    assert_eq!(
        build_db(
            &inputs,
            Coordinates {
                lat: f64::NAN,
                ..HERE
            },
            Region::World,
            8
        )
        .unwrap_err(),
        BuildError::InvalidCentre
    );
    let towns = vec![
        Town {
            name: "",
            state: "",
            coordinates: HERE,
            population: 0
        };
        MAX_INPUT_ROWS + 1
    ];
    assert_eq!(
        build_db(
            &BuildInputs {
                towns: &towns,
                ..Default::default()
            },
            HERE,
            Region::World,
            1
        )
        .unwrap_err(),
        BuildError::Limit
    );

    let rows: Vec<_> = (1..=MAX_STATIONS as u32 + 5)
        .map(|i| {
            let mut row = licence(i, &format!("K{i}"), 91.5);
            row.frequency = if i % 2 == 0 {
                Frequency::AmKhz(f64::from(530 + 10 * (i / 2 % 119)))
            } else {
                Frequency::FmMhz(87.9 + 0.2 * f64::from(i / 2 % 100))
            };
            row
        })
        .collect();
    assert_eq!(
        build_db(
            &BuildInputs {
                fcc: &rows,
                ..Default::default()
            },
            HERE,
            Region::Americas,
            usize::MAX
        )
        .unwrap()
        .stations
        .len(),
        MAX_STATIONS
    );
}
