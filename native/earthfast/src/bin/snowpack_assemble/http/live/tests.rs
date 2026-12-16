use super::*;
use crate::assemble::{http::Frozen, tests::temp, Sources};
use std::time::Instant;

// A local fake HTTP endpoint over subprocess pipes. It captures curl's
// request arguments and streams scripted responses as curl would deliver them.
fn fake(path: &Path, replies: &[&[u8]]) -> PathBuf {
    let script = path.join("server.sh");
    fs::write(
        &script,
        br#"
set -eu
dir=$1
shift
i=0
if [ -f "$dir/next" ]; then
    read -r i < "$dir/next"
fi
printf '%s\n' "$((i+1))" > "$dir/next"
printf '%s\n' "$@" > "$dir/request-$i"
exec /usr/bin/cat "$dir/response-$i"
"#,
    )
    .unwrap();
    for (i, reply) in replies.iter().enumerate() {
        fs::write(path.join(format!("response-{i}")), reply).unwrap();
    }
    script
}

fn get(url: &str, cap: usize) -> Request {
    Request {
        method: Method::Get,
        url: url.into(),
        range: None,
        if_match: None,
        max_bytes: cap,
    }
}

#[test]
fn j2c_live_policy() {
    for host in HOSTS {
        assert_eq!(
            validate(&get(&format!("https://{host}/tile"), 64)).unwrap(),
            host
        );
    }
    for url in [
        "http://gibs.earthdata.nasa.gov/tile",
        "https://gibs.earthdata.nasa.gov.example.org/tile",
        "https://gibs.earthdata.nasa.gov:443/tile",
        "https://gibs.earthdata.nasa.gov@noaadata.apps.nsidc.org/tile",
        "https://gibs.earthdata.nasa.gov\\@localhost/tile",
        "https://gibs.earthdata.nasa.gov/a#fragment",
    ] {
        assert!(validate(&get(url, 64)).is_err(), "{url}");
    }
    let mut req = get("https://noaa-gfs-bdp-pds.s3.amazonaws.com/test", 4);
    req.range = Some((4, 7));
    req.if_match = Some("\"ab-cd\"".into());
    assert!(validate(&req).is_ok());
    req.if_match = Some("\"ab\r\nX-Y:\"".into());
    assert!(validate(&req).is_err());
}

#[test]
fn j2c_live_head_range_redirect_and_streaming() {
    let d = temp();
    let mut live = Live::new(&d.0.join("cache")).unwrap();
    live.fake_server = Some(fake(&d.0, &[
        b"HTTP/1.1 200 OK\r\nContent-Length: 109\r\nETag: \"a1\"\r\n\r\n",
        b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 4-7/109\r\nContent-Length: 4\r\nETag: \"a1\"\r\n\r\ngrib",
        b"HTTP/1.1 302 Found\r\nLocation: http://localhost/forbidden\r\nContent-Length: 0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n123456",
    ]));
    let base = "https://noaa-gfs-bdp-pds.s3.amazonaws.com/test";
    let mut head = get(base, 0);
    head.method = Method::Head;
    let res = live.send(&head).unwrap();
    assert_eq!(
        (res.status, res.content_length, res.body.len()),
        (200, Some(109), 0)
    );
    let mut range = get(base, 4);
    range.range = Some((4, 7));
    range.if_match = res.etag;
    let res = live.send(&range).unwrap();
    assert_eq!((res.status, res.content_range), (206, Some((4, 7, 109))));
    assert_eq!(res.body, b"grib");
    assert_eq!(live.send(&get(base, 8)).unwrap().status, 302);
    assert!(live
        .send(&get(base, 4))
        .unwrap_err()
        .contains("streaming byte cap"));

    let request = |i| fs::read_to_string(d.0.join(format!("request-{i}"))).unwrap();
    assert!(request(0).contains("--head\n"));
    assert!(request(1).contains("--range\n4-7\n"));
    assert!(request(1).contains("If-Match: \"a1\""));
    for i in 0..4 {
        let captured = request(i);
        assert!(captured.starts_with("-q\n"));
        assert!(captured.contains("--proto\n=https\n"));
        assert!(captured.contains("--max-time\n60\n"));
        assert!(captured.contains("--connect-timeout\n10\n"));
        assert!(captured.contains("--retry\n0\n"));
        assert!(!captured.lines().any(|a| a == "--location" || a == "-L"));
        assert!(captured.contains(USER_AGENT));
        assert!(captured.contains("Accept-Encoding: identity"));
    }
    assert!(!d.0.join("request-4").exists());
}

#[test]
fn j2c_live_gibs_shared_cache_and_pacing() {
    let d = temp();
    let cache = d.0.join("cache");
    let mut a = Live::new(&cache).unwrap();
    let mut b = Live::new(&cache).unwrap();
    let reply = &b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\ntile"[..];
    let script = fake(&d.0, &[reply, reply, reply]);
    a.fake_server = Some(script.clone());
    b.fake_server = Some(script);
    let first = get("https://gibs.earthdata.nasa.gov/tile1", 8);
    let second = get("https://gibs.earthdata.nasa.gov/tile2", 8);
    let started = Instant::now();
    assert_eq!(a.send(&first).unwrap().body, b"tile");
    assert!(started.elapsed() >= GAP);
    assert_eq!(b.send(&first).unwrap().body, b"tile");
    assert_eq!(fs::read_to_string(d.0.join("next")).unwrap(), "1\n");
    assert_eq!(b.send(&second).unwrap().body, b"tile");
    assert_eq!(fs::read_to_string(d.0.join("next")).unwrap(), "2\n");
    assert!(started.elapsed() >= 2 * GAP);
}

#[test]
fn j2c_live_gibs_keeps_first_absence_through_backfill_and_pruning() {
    let d = temp();
    let cache = d.0.join("cache");
    let response_dir = d.0.join("frozen");
    let absent = &b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"[..];
    let present = &b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\ntile"[..];
    let script = fake(&d.0, &[absent, present]);
    let mut yesterday = Live::new(&cache).unwrap();
    yesterday.fake_server = Some(script.clone());
    let req = get("https://gibs.earthdata.nasa.gov/tile", 8);
    let mut first = Frozen::new(&response_dir, Some(Box::new(yesterday)), None);
    assert_eq!(first.send(&req).unwrap().status, 404);
    let mut before = Sources::default();
    first.record(&mut before).unwrap();

    let expired = cache.join("0");
    fs::create_dir(&expired).unwrap();
    let mut today = Live::new(&cache).unwrap();
    assert!(!expired.exists());
    today.fake_server = Some(script);
    let old = cache.join(today.cache_day.to_string());
    fs::create_dir_all(&old).unwrap();
    let next_day = today.cache_day + 1;
    fs::create_dir(cache.join("keep")).unwrap();
    {
        let _lane = lock(&cache.join("gibs.lock")).unwrap();
        assert_eq!(today.gibs(&req, next_day).unwrap().status, 200);
    }
    assert!(!old.exists());
    assert!(cache.join("keep").is_dir());
    assert_eq!(first.send(&req).unwrap().status, 404);
    let mut rerun = Frozen::new(&response_dir, Some(Box::new(today)), None);
    assert_eq!(rerun.send(&req).unwrap().status, 404);
    assert_eq!(fs::read_to_string(d.0.join("next")).unwrap(), "2\n");
    let mut after = Sources::default();
    rerun.record(&mut after).unwrap();
    assert_eq!(before.0, after.0);
    let mut replay = Frozen::new(&response_dir, None, Some(after));
    assert_eq!(replay.send(&req).unwrap().status, 404);
}
