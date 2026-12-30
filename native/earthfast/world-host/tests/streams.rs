use earth_world_host::{
    streams::{Available, Changes, Streams},
    Message,
};

fn ready() -> Available {
    Available {
        geo: true,
        traffic: true,
        roads: true,
        road_state: true,
        far: true,
        packs: true,
        horizon: true,
        plants: true,
        global: true,
    }
}

fn full() -> Message {
    serde_json::from_str(
        r#"{"type":"hello","geoTiles":17,"vegFlat":true,
        "trafficVisuals":2,"roadGeo":1,"roadPatch":1,"deckPieces":1,"swapGen":1,
        "farGeo":1,"farPack":1,"farHz":1,"plantGeo":1,"turbineGeo":1,
        "deckGuard":1,"readySet":1,"globalFar":1}"#,
    )
    .unwrap()
}

#[test]
fn reply_order_and_tracker_reuse() {
    let mut s = Streams::default();
    let mut msg = full();
    let first = s.hello(&msg, ready());
    assert!(first.replace_roads && first.replace_far && first.replace_vegetation);
    assert_eq!(
        s.echo().collect::<Vec<_>>(),
        [
            ("geoTiles", 17),
            ("trafficVisuals", 2),
            ("roadPatch", 1),
            ("roadGeo", 1),
            ("farGeo", 1),
            ("farPack", 1),
            ("farHz", 1),
            ("turbineGeo", 1),
            ("plantGeo", 1),
            ("globalFar", 1)
        ]
    );
    assert_eq!(s.hello(&msg, ready()), Changes::default());
    msg.remove("roadPatch");
    assert_eq!(
        s.hello(&msg, ready()),
        Changes {
            reskin_roads: true,
            drop_road_state: true,
            ..Changes::default()
        }
    );
    let delta = s.hello(&Message::new(), ready());
    assert!(delta.replace_vegetation && delta.replace_roads && delta.replace_far);
    assert!(!delta.reskin_roads);
    assert_eq!(s, Streams::default());
}

#[test]
fn legacy_number_and_exact_integer_semantics() {
    let msg = serde_json::from_str(
        r#"{"geoTiles":17.0,"vegFlat":1,"roadGeo":true,"readySet":true,
        "deckPieces":true,"roadPatch":1.0,"farGeo":1.0000000000000002,"plantGeo":"1",
        "turbineGeo":1.0,"globalFar":1237940039285380274899124224}"#,
    )
    .unwrap();
    let mut s = Streams::default();
    s.hello(&msg, ready());
    assert!(s.geo && s.roads.geo && s.ready_set && s.turbines);
    assert!(!s.flat && !s.roads.pieces && !s.patch && !s.far.geo && !s.plants && !s.global);
}

#[test]
fn traffic_requires_opt_in_after_every_handshake() {
    let mut s = Streams::default();
    let enable = serde_json::from_str(r#"{"enabled":true,"reset":true}"#).unwrap();
    assert!(!s.traffic_visuals(&enable));
    s.hello(&full(), ready());
    assert!(!s.traffic_visuals(&serde_json::from_str(r#"{"enabled":1,"reset":true}"#).unwrap()));
    assert!(!s.traffic_on);
    assert!(s.traffic_visuals(&enable));
    assert!(s.traffic_on);
    s.hello(&full(), ready());
    assert!(s.traffic_capable && !s.traffic_on);
}

#[test]
fn missing_providers_only_disable_dependent_paths() {
    let mut s = Streams::default();
    s.hello(
        &full(),
        Available {
            roads: false,
            ..ready()
        },
    );
    assert!(s.geo && s.traffic_capable && s.global);
    assert!(!s.patch && !s.roads.geo && !s.far.geo && !s.far.pack && !s.far.horizon);
    s.hello(
        &full(),
        Available {
            geo: false,
            ..ready()
        },
    );
    assert_eq!(
        s.echo().collect::<Vec<_>>(),
        [("turbineGeo", 1), ("plantGeo", 1)]
    );
    s.hello(
        &full(),
        Available {
            road_state: false,
            packs: false,
            ..ready()
        },
    );
    assert!(s.far.horizon && s.roads.geo && !s.patch && !s.far.pack);
}
