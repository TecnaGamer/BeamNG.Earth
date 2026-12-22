use earth_world_host::leases::{Attachment, Registry};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn attach(r: &mut Registry, id: u64, msg: Value) -> Attachment {
    r.attach(
        id,
        msg.as_object().unwrap(),
        "world",
        4,
        |id| matches!(id, 1 | 2),
        || Ok([id as u8; 16]),
    )
    .unwrap()
}
fn resume(token: &str, slots: Value) -> Value {
    json!({"streamLease":1,"leaseSession":"world","leaseId":token,
           "slotSession":"world","slotsHeld":slots,"held":[1,3,1]})
}
fn disconnect(r: &mut Registry, id: u64) {
    r.disconnect(id, 10., None, Default::default(), false)
}

#[test]
fn reconnect_supersedes_old_socket_and_ignores_acknowledgements() {
    let mut r = Registry::default();
    let token = attach(&mut r, 1, json!({"streamLease":1})).token;
    assert!(r.sent(1, 2, 13));
    let msg = resume(&token, json!([[2.0, 14.0], [2, 12]]));
    let joined = attach(&mut r, 2, msg);
    assert_eq!(joined.replaced, Some(1));
    assert_eq!(joined.token, token);
    assert_eq!(r.held_anchors().collect::<Vec<_>>(), [1]);
    assert!(!r.sent(1, 2, 16));
    disconnect(&mut r, 1);
    assert!(r.gone(1, &json!([[2, 14]])).is_empty());
    assert!(r.gone(2, &json!([[2,12],[2,13],{},{"1":2}])).is_empty());
    assert!(r.held(2));
    assert_eq!(r.gone(2, &json!({"a":{"1":2,"2":14.0},"b":[2,14]})), [2]);
    assert!(!r.held(2));
}

#[test]
fn repeated_hello_preserves_sends_until_a_complete_reconnect() {
    let mut r = Registry::default();
    let token = attach(&mut r, 1, json!({"streamLease":1.0})).token;
    r.sent(1, 0, 5);
    let msg = resume(&token, json!({}));
    assert!(attach(&mut r, 1, msg.clone()).released.is_empty());
    assert!(r.held(0));
    disconnect(&mut r, 1);
    assert_eq!(attach(&mut r, 2, msg).released, [0]);
    assert!(!r.held(0));
}

#[test]
fn invalid_or_foreign_resume_cannot_evict_a_live_connection() {
    let mut r = Registry::default();
    let token = attach(&mut r, 1, json!({"streamLease":true})).token;
    r.sent(1, 1, 3);
    for (i, slots) in [
        json!(null),
        json!([[1, 5], [4, 1]]),
        json!([[true, 1]]),
        json!([[1, 1.5]]),
        json!([[1, 0]]),
        json!([[1, 9007199254740992u64]]),
        json!([{"1":1,"2":3}]),
    ]
    .into_iter()
    .enumerate()
    {
        let bad = attach(&mut r, 2 + i as u64, resume(&token, slots));
        assert!(bad.invalid_snapshot);
        assert!(bad.replaced.is_none());
        assert_ne!(bad.token, token);
    }
    for field in ["held", "slotSession"] {
        let mut msg = resume(&token, json!([]));
        msg[field] = json!([false]);
        assert!(attach(&mut r, if field == "held" { 11 } else { 12 }, msg).invalid_snapshot);
    }
    let mut other = resume(&token, json!([]));
    other["leaseSession"] = json!("elsewhere");
    assert_ne!(attach(&mut r, 13, other).token, token);
    assert_eq!(r.gone(1, &json!([[1, 3]])), [1]);
}

#[test]
fn grace_and_shared_slots_wait_for_the_last_game() {
    let mut r = Registry::default();
    for id in 1..=2 {
        attach(&mut r, id, json!({}));
        assert!(r.sent(id, 1, 9));
        assert!(r.sent(id, 1, 10));
    }
    disconnect(&mut r, 1);
    assert!(r.expire(909.99, 900.).is_empty());
    assert!(r.gone(2, &json!([[1, 10]])).is_empty());
    assert!(r.held(1));
    assert_eq!(r.expire(910., 900.), [1]);
    assert!(!r.held(1));
    assert!(r.sent(2, 2, 11));
    assert_eq!(r.expire(1e9, 0.), Vec::<usize>::new());
    assert!(r.held(2));
}

#[test]
fn pinned_terrain_sessions_and_anchors_survive_disconnect() {
    let mut r = Registry::default();
    let token = attach(&mut r, 1, json!({"streamLease":1})).token;
    let sessions = BTreeSet::from(["old".to_owned()]);
    r.sent(1, 0, 33);
    r.set_anchors(1, BTreeSet::from([2]));
    r.disconnect(1, 1., Some(1), sessions.clone(), true);
    assert!(r.expire(1000., 0.).is_empty());
    assert_eq!(r.detached_sessions().collect::<Vec<_>>(), ["old"]);
    assert_eq!(r.held_anchors().collect::<Vec<_>>(), [1, 2]);
    attach(&mut r, 2, resume(&token, json!([[0, 33]])));
    assert_eq!(r.saved_sessions(2), Some(&sessions));
    assert!(!r.release_pin(&token, 1));
    r.disconnect(2, 1., None, sessions, true);
    assert!(!r.release_pin(&token, 1));
    assert!(r.release_pin(&token, 2));
    assert_eq!(r.expire(2., 0.), [0]);
}

#[test]
fn pre_hello_lease_and_collision_are_isolated() {
    let mut r = Registry::default();
    let token = attach(&mut r, 1, json!({})).token;
    r.sent(1, 1, 2);
    assert_ne!(attach(&mut r, 2, resume(&token, json!([]))).token, token);
    let failed = r.attach(
        3,
        &Default::default(),
        "world",
        0,
        |_| false,
        || Ok([1; 16]),
    );
    assert!(failed.is_err());
    assert!(r.held(1));
    assert!(!r.sent(3, 1, 5));
}
