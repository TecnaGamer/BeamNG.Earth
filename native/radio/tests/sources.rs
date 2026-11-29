#![cfg(feature = "db")]

use radio::sources::*;
use radio::text::{NAME_CAP, TITLE_CAP};
use serde_json::json;

macro_rules! fixture {
    ($file:literal) => {
        include_bytes!(concat!("fixtures/sources/", $file)).as_slice()
    };
}

#[test]
fn radio_browser_records_and_untrusted_urls() {
    let parsed = rb::parse(fixture!("rb.json")).unwrap();
    assert_eq!(parsed.len(), 2);
    let wbjc = &parsed[0];
    assert_eq!(wbjc.stationuuid, "f93afd23-8086-42c8-bf9c-bd15413e28b4");
    assert_eq!(wbjc.name, "WBJC 91.5 FM - Baltimore");
    assert_eq!((wbjc.codec.as_str(), wbjc.bitrate_kbps), ("AAC+", Some(64)));
    assert_eq!(wbjc.coordinates, None);
    let long = format!("http://127.1/{}", "a".repeat(1900));
    let mut row = json!({"stationuuid":wbjc.stationuuid,"name":" C\u{202e}afe\u{301}\nFM ",
        "url":long, "url_resolved":"http://exam\u{202e}ple.org/","tags":"x".repeat(500),
        "geo_lat":"39.7","geo_long":-76.5});
    let run = |v: &serde_json::Value| rb::parse(json!([false, v]).to_string().as_bytes()).unwrap();
    let rows = run(&row);
    assert_eq!(rows[0].name, "Café FM");
    assert_eq!(
        rows[0].coordinates,
        Some(Coordinates {
            lat: 39.7,
            lon: -76.5
        })
    );
    assert_eq!(rows[0].tags.len(), TITLE_CAP);
    assert_eq!(rows[0].url.as_deref(), Some(long.as_str()));
    assert_eq!(rows[0].url_resolved, None);
    row["url"] = json!("x".repeat(2049));
    assert!(run(&row).is_empty());
    assert!(rb::parse(br#"{"stations":[]}"#).is_err());
}

#[test]
fn fcc_fm_and_am_engineering_fields() {
    let fm = fcc::parse(fixture!("fmq.txt"), Band::Fm).unwrap();
    assert_eq!(fm.len(), 4);
    let station = &fm[0];
    assert_eq!(station.call, "KVOD");
    assert_eq!(station.facility_id, Some(83535));
    assert_eq!(station.frequency, Frequency::FmMhz(88.1));
    assert_eq!((&*station.class, &*station.status), ("C3", "LIC"));
    assert_eq!((station.power_kw, station.haat_m), (Some(4.4), Some(238.0)));
    assert!((station.coordinates.lat - (39.0 + 43.0 / 60.0 + 58.0 / 3600.0)).abs() < 1e-10);
    assert!((station.coordinates.lon + 105.0 + 14.0 / 60.0 + 10.0 / 3600.0).abs() < 1e-10);
    assert_eq!(fm[3].class, "C1");
    let am = fcc::parse(fixture!("amq.txt"), Band::Am).unwrap();
    assert_eq!(am.len(), 4);
    assert_eq!(am[3].call, "KDCO");
    assert!((am[3].coordinates.lat - (39.0 + 41.0 / 60.0)).abs() < 1e-10);
    assert_eq!(am[0].frequency, Frequency::AmKhz(560.0));
    assert_eq!(
        (am[0].facility_id, am[0].power_kw, am[0].haat_m),
        (Some(35088), Some(5.0), None)
    );
    assert_eq!(
        (&*am[0].call, &*am[0].hours, &*am[0].class, &*am[0].status),
        ("KLZ", "Unlimited", "B", "LIC")
    );
    assert_eq!(am[1].facility_id, am[2].facility_id);
    assert_eq!(am[2].hours, "Nighttime");
    assert!(fcc::parse(fixture!("fmq.txt"), Band::Am)
        .unwrap()
        .is_empty());
    assert!(fcc::parse(b"|broken|", Band::Fm).unwrap().is_empty());
    assert!(fcc::parse(b"<html>Error</html>", Band::Am).is_err());
    assert!(fcc::parse(b"  \n", Band::Am).unwrap().is_empty());
    let row = std::str::from_utf8(fixture!("fmq.txt"))
        .unwrap()
        .lines()
        .next()
        .unwrap();
    for (i, value) in [(23, "EAST"), (21, "600"), (20, "90")] {
        let mut fields: Vec<_> = row.split('|').collect();
        fields[i] = value;
        assert!(fcc::parse(fields.join("|").as_bytes(), Band::Fm)
            .unwrap()
            .is_empty());
    }
}

#[test]
fn wikidata_coordinates_quantity_and_optional_bindings() {
    let doc = fixture!("wikidata.json");
    let row = &wikidata::parse(doc).unwrap()[0];
    assert_eq!(
        (&*row.qid, &*row.name, &*row.call),
        ("Q7959306", "Example FM", "WTEST")
    );
    assert_eq!(row.frequency, Some(Frequency::FmMhz(91.5)));
    assert_eq!(
        row.coordinates,
        Coordinates {
            lat: 39.3,
            lon: -76.6
        }
    );
    assert_eq!(row.stream.as_deref(), Some("https://relay.example/wtest"));
    let orig = std::str::from_utf8(doc).unwrap();
    let am = orig.replace("+91.5", "770000").replace("Q732707", "Q39369");
    assert_eq!(
        wikidata::parse(am.as_bytes()).unwrap()[0].frequency,
        Some(Frequency::AmKhz(770.0))
    );
    assert_eq!(
        wikidata::parse(orig.replace("Q732707", "Q999").as_bytes()).unwrap()[0].frequency,
        None
    );
    for bad in [
        "Point(1 NaN)",
        "Point(181 0)",
        "Point(1 2)extra",
        "Point(1 2 3)",
    ] {
        assert!(
            wikidata::parse(orig.replace("Point(-76.6 39.3)", bad).as_bytes())
                .unwrap()
                .is_empty()
        );
    }
    assert!(wikidata::parse(br#"{"results":{"bindings":{}}}"#).is_err());
}

#[test]
fn icecast_flat_fields_and_entities() {
    let stations = icecast::parse(fixture!("yp.xml")).unwrap();
    assert_eq!(stations.len(), 2);
    assert_eq!(stations[0].server_name, "Post & Beam");
    assert_eq!(stations[0].listen_url, "https://relay.example/a?x=1&y=2");
    assert_eq!(
        (&*stations[0].genre, stations[0].bitrate_kbps),
        ("Folk", Some(128))
    );
    let name = " &quot;&lt;Hi&gt;&#39;&#x1F4FB;\u{2066}<!--comment-->&amp;\nRadio ";
    let doc = format!("<directory><entry><server_name>{name}</server_name><listen_url>file:abc</listen_url></entry></directory>");
    assert_eq!(
        icecast::parse(doc.as_bytes()).unwrap()[0].server_name,
        "\"<Hi>'📻& Radio"
    );
    for entity in [
        "&#0;",
        "&#xD800;",
        "&#xFFFF;",
        "&#xFFFE;",
        "&#31;",
        "&#x110000;",
        "&#00000039;",
        "&#x00000041;",
        "&#;",
        "&#x;",
        "&#-1;",
        "&#+39;",
        "&#39",
    ] {
        let doc = format!("<directory><entry><x>{entity}</x></entry></directory>");
        assert!(icecast::parse(doc.as_bytes()).is_err(), "{entity}");
    }
    for bad in [
        "<!DOCTYPE directory SYSTEM 'file:foo'><directory/>",
        "<directory><entry><unknown>&#0;</unknown></entry></directory>",
        "<directory><entry><unknown>&other;</unknown></entry></directory>",
        "<directory><entry><x><y/></x></entry></directory>",
        "<directory><entry></directory>",
        "<directory/><directory/>",
        "<directory><entry><x/><x/></entry></directory>",
        "<directory><![CDATA[foo]]></directory>",
    ] {
        assert!(icecast::parse(bad.as_bytes()).is_err(), "{bad}");
    }
}

#[test]
fn nwr_array_literals_constructors_and_sparse_writes() {
    let rows = nwr::parse(fixture!("nwr.js")).unwrap();
    assert_eq!(rows.len(), 1);
    let row = &rows[0];
    assert_eq!(
        (&*row.call, row.frequency_mhz, row.power_kw),
        ("KEC83", 162.4, Some(1.0))
    );
    assert_eq!(
        row.coordinates,
        Coordinates {
            lat: 39.3,
            lon: -76.6
        }
    );
    assert_eq!(
        (&*row.site, &*row.state, &*row.status),
        ("Example Site", "MD", "NORMAL")
    );
    assert_eq!(row.county_zones, ["MDC001", "MDC003"]);
    let good = std::str::from_utf8(fixture!("nwr.js")).unwrap();
    let escaped = good
        .replace("var LAT =", "var LAT /* site */\n =")
        .replace("'Example Site'", r#""\x45ast\u202E\n\ud83d\udcfb""#)
        .replace("[0,1000]", "[,1000]")
        .replace("[0, 162400]", "[null, 162400]");
    assert_eq!(nwr::parse(escaped.as_bytes()).unwrap()[0].site, "East 📻");
    for bad in [
        "LAT[8192]=1;",
        "FREQ[1]=f();",
        "var SITE=[2+3];",
        "SITE[1]=process.exit();",
        "var SITE=[['a']];",
        "var SITE=new Array(9999999);",
        "var SITE=['unterminated];",
        r"var SITE=['\ude00'];",
        r"var SITE=['\ud800\u0001'];",
        "/*",
    ] {
        assert!(
            nwr::parse(format!("{good}\n{bad}").as_bytes()).is_err(),
            "{bad}"
        );
    }
    assert!(nwr::parse(good.replace("162400", "162405").as_bytes())
        .unwrap()
        .is_empty());
    assert!(nwr::parse(good.replace("0, 162400", "162400").as_bytes()).is_err());
    let guam = good.replace("39.3", "13.5").replace("76.6", "144.8");
    assert_eq!(
        nwr::parse(guam.as_bytes()).unwrap()[0].coordinates.lon,
        144.8
    );
}

#[test]
fn nws_fields_and_forecast_fallback() {
    let a = &nws::parse_alerts(fixture!("alerts.json")).unwrap()[0];
    assert_eq!((&*a.event, &*a.severity), ("Flood Warning", "Severe"));
    assert_eq!(a.headline, "Flood Warning for Example County");
    assert_eq!(a.description, "River levels will rise overnight.");
    let rows = nws::parse_forecast(fixture!("forecast.json")).unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0].forecast, "Mostly cloudy, with a low near 40.");
    assert_eq!((&*rows[1].name, &*rows[1].forecast), ("Friday", "Rain"));
    assert!(nws::parse_alerts(br#"{"features":{}}"#).is_err());
    assert!(nws::parse_forecast(br#"{"periods":[]}"#).is_err());
    assert!(nws::parse_alerts(br#"{"features":[{"properties":3}]}"#)
        .unwrap()
        .is_empty());
    let s = json!({"properties":{"periods":[{"name":"A".repeat(400),"detailedForecast":"🚗".repeat(200)}]}});
    let p = &nws::parse_forecast(s.to_string().as_bytes()).unwrap()[0];
    assert_eq!((p.name.len(), p.forecast.len()), (NAME_CAP, TITLE_CAP));
}

#[test]
fn radio_garden_places_channel_pages_and_bad_rows() {
    let p = &radiogarden::parse_places(fixture!("places.json")).unwrap()[0];
    assert_eq!(
        (&*p.id, &*p.title, &*p.country, p.size),
        ("place_1", "Mill Bay", "Example Islands", Some(7))
    );
    assert_eq!(
        p.coordinates,
        Coordinates {
            lat: 32.6,
            lon: -64.5
        }
    );
    let c = radiogarden::parse_channels(fixture!("channels.json")).unwrap();
    assert_eq!(c.len(), 2);
    assert_eq!((&*c[0].id, &*c[0].title), ("ch_1", "Night Shift"));
    assert_eq!(
        (&*c[1].id, c[1].website.as_deref()),
        ("ch_2", Some("https://day.example/"))
    );
    assert!(
        radiogarden::parse_places(br#"{"data":{"list":[{"id":"x","geo":[0,91]}]}}"#)
            .unwrap()
            .is_empty()
    );
    assert!(radiogarden::parse_channels(br#"{"data":{"content":[{"items":"wrong"}]}}"#).is_err());
}

#[test]
fn tunein_audio_outlines_and_xml_rejections() {
    let stations = tunein::parse(fixture!("tunein.opml")).unwrap();
    assert_eq!(stations.len(), 1);
    assert_eq!(
        (
            &*stations[0].guide_id,
            &*stations[0].text,
            &*stations[0].subtext
        ),
        ("s123", "Night & Day", "Mill Bay")
    );
    assert_eq!(
        stations[0].url.as_deref(),
        Some("https://radio.example/tune?id=s123&v=1")
    );
    for bad in [
        "<!DOCTYPE opml><opml/>",
        "<opml><body><outline a='&bad;'/></body></opml>",
        "<opml><body><outline a='x' a='y'/></body></opml>",
        "<opml><body><outline type=audio/></body></opml>",
        "<opml><body/></opml>junk",
    ] {
        assert!(tunein::parse(bad.as_bytes()).is_err(), "{bad}");
    }
    assert!(
        tunein::parse(b"<opml><body><outline guide_id='s01' type='audio'/></body></opml>")
            .unwrap()
            .is_empty()
    );
}

#[test]
fn iheart_stream_priority_and_market() {
    let s = &iheart::parse(fixture!("iheart.json")).unwrap()[0];
    assert_eq!(
        (&*s.id, &*s.call, &*s.name, &*s.city, &*s.state),
        ("345", "WTEST-FM", "Night Shift", "Mill Bay", "NY")
    );
    assert_eq!(s.frequency, Frequency::FmMhz(97.5));
    assert_eq!(
        s.streams,
        [
            "http://relay.example/test",
            "https://relay.example/live.m3u8"
        ]
    );
    assert!(iheart::parse(br#"{"hits":"[]"}"#).is_err());
    let doc = std::str::from_utf8(fixture!("iheart.json"))
        .unwrap()
        .replace("\"97.5\"", "\"NaN\"");
    assert!(iheart::parse(doc.as_bytes()).unwrap().is_empty());
}

#[test]
fn streamtheworld_probe_status_and_location() {
    let p = streamtheworld::parse(fixture!("mount.http")).unwrap();
    assert_eq!(p.status, 302);
    assert!(p.available());
    assert_eq!(p.location.as_deref(), Some("https://relay.example/test"));
    for status in [200, 403, 404] {
        let doc = format!("HTTP/1.0 {status} Test\r\n\r\n");
        assert_eq!(
            streamtheworld::parse(doc.as_bytes()).unwrap().available(),
            status == 200
        );
    }
    for bad in [
        "HTTP/1.1 302 Found\r\n\r\n",
        "HTTP/1.1 302 Found\r\nLocation: a\r\nLOCATION: b\r\n\r\n",
        "HTTP/1.1 200 OK\n\n",
        "HTTP/1.1 200 OK\r\nBad header: x\r\n\r\n",
        "HTTP/1.1 200 OK\r\nHeader: x\u{0}\r\n\r\n",
    ] {
        assert!(streamtheworld::parse(bad.as_bytes()).is_err(), "{bad:?}");
    }
}

#[test]
fn radio_browser_accepts_long_ignored_strings_and_large_batches() {
    let mut row = json!({"stationuuid":"12345678-aaaa-bbbb-cccc-000000000001",
                         "name":"Test Radio","url":"https://audio.example/live"});
    row["ignored"] = json!("x".repeat(16_385));
    assert_eq!(
        rb::parse(json!([row]).to_string().as_bytes())
            .unwrap()
            .len(),
        1
    );
    row.as_object_mut().unwrap().remove("ignored");
    for key in [
        "tags",
        "codec",
        "votes",
        "bitrate",
        "country",
        "countrycode",
        "state",
        "language",
        "homepage",
        "favicon",
        "latitude",
        "longitude",
        "clickcount",
        "clicktrend",
        "lastcheckok",
        "lastchangetime",
        "hls",
        "url_resolved",
    ] {
        row[key] = json!("");
    }
    let row = row.to_string();
    let batch = format!("[{}]", vec![row; 16_384].join(","));
    assert_eq!(rb::parse(batch.as_bytes()).unwrap().len(), 16_384);
}

#[test]
fn noaa_ccl_extract_and_unknown_statements() {
    let mut doc = br#"unknown(); var other = "a; LAT[9000]=3;";
!ignored()
LAT.push(42);
"#
    .to_vec();
    doc.extend_from_slice(fixture!("CCL.js"));
    let rows = nwr::parse(&doc).unwrap();
    assert_eq!(rows.len(), 16);
    assert_eq!(
        (&*rows[0].call, &*rows[0].site, rows[0].power_kw),
        ("KJY87", "Cold Bay", Some(0.005))
    );
}

#[test]
#[ignore = "uses the local read-only radio reference files"]
fn local_directory_exports() {
    let dir = std::path::PathBuf::from(std::env::var_os("HOME").unwrap())
        .join("bnge-tests/radiofixtures");
    use std::io::Read;
    let read = |name, cap_mib| {
        let mut data = Vec::new();
        std::fs::File::open(dir.join(name))
            .unwrap()
            .take(cap_mib * 1024 * 1024 + 1)
            .read_to_end(&mut data)
            .unwrap();
        data
    };
    let yp = icecast::parse(&read("yp.xml", 32_u64)).unwrap();
    let ccl = nwr::parse(&read("CCL.js", 4)).unwrap();
    let fm = fcc::parse(&read("fmq_list4.txt", 4), Band::Fm).unwrap();
    let am = fcc::parse(&read("amq_list4.txt", 8), Band::Am).unwrap();
    println!(
        "Icecast {} stations, NOAA {} coverage rows, FCC {} FM and {} AM records",
        yp.len(),
        ccl.len(),
        fm.len(),
        am.len()
    );
    assert!(!yp.is_empty() && !ccl.is_empty() && !fm.is_empty() && !am.is_empty());
}

#[test]
fn structural_limits_apply_to_ignored_fields_and_invalid_rows() {
    use ParseError::Limit;
    let nested = format!("{}0{}", "[".repeat(25), "]".repeat(25));
    let fields = (0..65)
        .map(|i| format!("\"f{i}\":null"))
        .collect::<Vec<_>>()
        .join(",");
    let many = format!("[{}null]", "null,".repeat(16_384));
    for s in [nested, format!("[{{{fields}}}]"), many] {
        assert_eq!(rb::parse(s.as_bytes()), Err(Limit));
    }
    let tiny_maps = format!("[{}]", vec!["{}"; 8193].join(","));
    let doc = format!("[{}]", vec![tiny_maps; 16].join(","));
    assert_eq!(rb::parse(doc.as_bytes()), Err(Limit));
    assert_eq!(fcc::parse("|".repeat(70).as_bytes(), Band::Fm), Err(Limit));
    assert_eq!(
        fcc::parse("|bad\n".repeat(16_385).as_bytes(), Band::Am),
        Err(Limit)
    );
    let too_many = format!("<directory>{}</directory>", "<entry/>".repeat(65_537));
    assert_eq!(icecast::parse(too_many.as_bytes()), Err(Limit));
    let deep = format!(
        "<opml><body>{}{}</body></opml>",
        "<outline>".repeat(16),
        "</outline>".repeat(16)
    );
    assert_eq!(tunein::parse(deep.as_bytes()), Err(Limit));
    assert_eq!(nwr::parse(b"SITE[8192]='x';"), Err(Limit));
    assert_eq!(streamtheworld::parse(&vec![0; 16 * 1024 + 1]), Err(Limit));
    assert_eq!(nws::parse_alerts(&vec![0; 512 * 1024 + 1]), Err(Limit));
}

// Exercise all public parsers on both partially valid documents and arbitrary bytes.
// Fixed seed and small cases keep this repeatable in the normal offline test run.
fn fuzz<T>(input: &[u8], parse: impl Fn(&[u8]) -> T) {
    let mut state = 0x9e37_79b9u32;
    for n in 0..64 {
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state
        };
        let prefix = next() as usize % (input.len() + 1);
        parse(&input[..prefix]);
        let mut changed = input.to_vec();
        for _ in 0..=n % 4 {
            let i = next() as usize % changed.len();
            changed[i] = next() as u8;
        }
        parse(&changed);
        let noise: Vec<_> = (0..n).map(|_| next() as u8).collect();
        parse(&noise);
    }
}

macro_rules! fuzz_case {
    ($test:ident,$fixture:literal,$parser:expr) => {
        #[test]
        fn $test() {
            fuzz(fixture!($fixture), $parser);
        }
    };
}

fuzz_case!(fuzz_rb, "rb.json", rb::parse);
fuzz_case!(fuzz_fmq, "fmq.txt", |b| fcc::parse(b, Band::Fm));
fuzz_case!(fuzz_amq, "amq.txt", |b| fcc::parse(b, Band::Am));
fuzz_case!(fuzz_wikidata, "wikidata.json", wikidata::parse);
fuzz_case!(fuzz_icecast, "yp.xml", icecast::parse);
fuzz_case!(fuzz_nwr, "nwr.js", nwr::parse);
fuzz_case!(fuzz_alerts, "alerts.json", nws::parse_alerts);
fuzz_case!(fuzz_forecast, "forecast.json", nws::parse_forecast);
fuzz_case!(fuzz_places, "places.json", radiogarden::parse_places);
fuzz_case!(fuzz_channels, "channels.json", radiogarden::parse_channels);
fuzz_case!(fuzz_tunein, "tunein.opml", tunein::parse);
fuzz_case!(fuzz_iheart, "iheart.json", iheart::parse);
fuzz_case!(fuzz_probe, "mount.http", streamtheworld::parse);
