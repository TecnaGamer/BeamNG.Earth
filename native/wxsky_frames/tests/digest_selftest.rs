mod support;

use sha2::{Digest, Sha256};

fn main() {
    let model = support::model().encode().unwrap();
    let satellite = support::satellite().encode().unwrap();
    assert_eq!(model.bytes, support::MOD);
    assert_eq!(satellite.bytes, support::CLD);
    let mut hash = Sha256::new();
    hash.update(model.bytes);
    hash.update(satellite.bytes);
    let digest = format!("{:x}", hash.finalize());
    assert_eq!(
        digest,
        "7707a67067a325192fc23e44150230261ec460dc851b00b7e258e99077670404"
    );
    println!("wxsky_frames golden SHA-256 {digest}");
}
