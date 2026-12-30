use super::*;

fn block(rows: &[(usize, [u8; SIZE])]) -> Vec<u8> {
    let mut block = vec![0; SLOTS * SIZE];
    for &(slot, row) in rows {
        block[slot * SIZE..(slot + 1) * SIZE].copy_from_slice(&row);
    }
    block
}

#[test]
fn a_host_rejoins_at_the_back_and_waits_also_count() {
    let mut a = Activity::default();
    a.begin(Some("b"));
    a.wait("a", true);
    assert_eq!(a.top(), Some(("b", 1)));
    a.end(42, Some("b"));
    a.begin(Some("b"));
    assert_eq!(a.top(), Some(("a", 1)));
    a.wait("b", true);
    assert_eq!(a.top(), Some(("b", 2)));
    a.wait("b", false);
    a.end(0, Some("b"));
    a.wait("a", false);
    a.end(0, None);
    assert_eq!(a.top(), None);
    assert_eq!(a.hosts.len(), 0);
    assert_eq!(a.bytes, 42);
    assert_eq!(a.active, 0);
}

#[test]
fn ownership_precedes_recycling_and_a_live_slot_never_expires() {
    let mut a = Activity::default();
    let row = a.record(10, 100., -1, 0);
    assert_eq!(claim(&block(&[(10, row)]), 10, 800.), Some((10, false)));
    let full = row.repeat(SLOTS);
    assert_eq!(claim(&full, 20, 220.), None);
    assert_eq!(claim(&full, 20, 220.0001), Some((0, true)));
    a.begin(None);
    let busy = a.record(10, 100., -1, 0).repeat(SLOTS);
    assert_eq!(claim(&busy, 20, 800.), None);
    assert_eq!(claim(&busy[..SIZE], 10, 800.), Some((0, false)));
    assert_eq!(claim(&busy[..SIZE], 20, 800.), None);
}

#[test]
fn packed_layout_little_endian_and_unrepresentable_bytes() {
    let mut a = Activity::default();
    a.end(0x12345678, None);
    a.wait("map", true);
    a.begin(Some("map"));
    let row = a.record(230, 0.5, -1, 2);
    assert_eq!(&row[0..8], &230_i64.to_le_bytes());
    assert_eq!(&row[8..16], &1_i64.to_le_bytes());
    assert_eq!(&row[16..24], &[120, 86, 52, 18, 0, 0, 0, 0]);
    assert_eq!(&row[24..32], &0.5f64.to_le_bytes());
    assert_eq!(&row[32..], &[255, 255, 255, 255, 2, 0, 0, 0, 1, 0, 0, 0]);
    a.end(i128::from(i64::MAX), Some("map"));
    a.begin(None);
    let partial = a.record(230, 1., -1, 0);
    assert_eq!(&partial[..16], &row[..16]);
    assert_eq!(&partial[16..], &[0; 28]);
}

#[test]
fn overflow_clears_only_the_failed_field_and_following_fields() {
    let mut a = Activity::default();
    a.begin(Some("photos"));
    let full = a.record(44, 1., 7, 1);
    let overflow = i64::from(i32::MAX) + 1;
    let count = a.record(44, 1., 7, overflow);
    assert_eq!(&count[..36], &full[..36]);
    assert_eq!(&count[36..], &[0; 8]);
    a.waiting = overflow;
    assert_eq!(a.record(44, 1., 7, 1), full);
    a.bytes = i128::from(i64::MIN) - 1;
    let bytes = a.record(44, 1., 7, 1);
    assert_eq!(&bytes[..16], &full[..16]);
    assert_eq!(&bytes[16..], &[0; 28]);
}

#[test]
fn sum_each_nonempty_slot_and_preserve_first_host_ties() {
    let mut a = Activity::default();
    a.begin(Some("map"));
    a.wait("map", true);
    let row = |i, n| a.record(100, 1., i, n);
    let data = block(&[
        (1, row(9, 2)),
        (4, row(4, 4)),
        (6, row(9, 2)),
        (7, row(-1, 12)),
    ]);
    assert_eq!(snapshot(&data, true), (4, 0, Some(9), 4));
    assert_eq!(snapshot(&data, false), (4, 0, None, 0));
    assert_eq!(snapshot(&data[..data.len() - 1], true), (0, 0, None, 0));
}

#[test]
fn count_totals_beyond_one_process_range_without_index_allocations() {
    let mut a = Activity::default();
    a.end(i128::from(i64::MAX), None);
    let data = a.record(1, 0., i32::MAX, i32::MAX as i64).repeat(SLOTS);
    assert_eq!(
        snapshot(&data, true),
        (0, i128::from(i64::MAX) * SLOTS as i128, Some(i32::MAX), 0)
    );
}

#[test]
fn a_burst_and_the_rate_window_have_different_boundaries() {
    let mut m = Meter::default();
    let mb = 1_000_000;
    assert_eq!(m.read(0., 1, 0), (1, 0., 0.));
    assert_eq!(m.read(0.25, 1, mb), (1, 1., 0.));
    assert_eq!(m.read(0.5, 1, mb), (1, 1., 2.));
    assert_eq!(m.read(4.25, 0, 5 * mb), (0, 5., 1.));
    assert_eq!(m.read(9.25, 1, 10 * mb), (1, 0., 1.));
    assert_eq!(m.read(10., 1, 0), (1, 0., 0.));
    assert_eq!(m.samples.len(), 3);
}
