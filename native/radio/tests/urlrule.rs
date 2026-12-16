//! R1 plan 5.2. Resolver answers are literal fixture data. No socket is opened.
use radio::urlrule::{
    CheckedAddr, CheckedTarget, Resolver, StreamUrl, UrlError, DNS_TIMEOUT, MAX_DNS_ADDRS,
    MAX_REDIRECTS, MAX_URL_BYTES,
};
use std::cell::RefCell;
use std::collections::VecDeque;
use std::net::{IpAddr, SocketAddr};
use std::time::{Duration, Instant};

struct Mock {
    answers: RefCell<VecDeque<Result<Vec<IpAddr>, UrlError>>>,
    calls: RefCell<Vec<String>>,
    local: Vec<(IpAddr, u8)>,
}

impl Mock {
    fn new(answers: &[&[&str]]) -> Self {
        let replies = answers
            .iter()
            .map(|ips| Ok(ips.iter().map(|ip| ip.parse().unwrap()).collect()))
            .collect();
        Self {
            answers: RefCell::new(replies),
            calls: RefCell::new(vec![]),
            local: vec![],
        }
    }
}

impl Resolver for Mock {
    fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
        for &(ip, prefix) in &self.local {
            report(ip, prefix);
        }
        Ok(())
    }

    fn resolve(
        &self,
        host: &str,
        deadline: Instant,
        report: &mut dyn FnMut(IpAddr),
    ) -> Result<(), UrlError> {
        self.calls.borrow_mut().push(host.to_string());
        assert!(host.ends_with('.'));
        assert!(deadline.saturating_duration_since(Instant::now()) <= DNS_TIMEOUT);
        for ip in self
            .answers
            .borrow_mut()
            .pop_front()
            .expect("unexpected DNS lookup")?
        {
            report(ip);
        }
        Ok(())
    }
}

const PUBLIC: &[&str] = &["93.184.216.34", "2606:4700::1"];

fn open(s: &str, resolver: &impl Resolver) -> Result<CheckedTarget, UrlError> {
    StreamUrl::parse(s)?.check(resolver)
}

#[test]
fn schemes_authorities_paths_and_ports() {
    for s in [
        r"file:///etc/passwd",
        "FILE:/track",
        "ftp://example.com/x",
        "data:text/plain,x",
        "rtmp://example.com/",
        "mms://example.com/",
        "udp://example.com/",
        "tcp://example.com/",
        "concat:x",
        "subfile:x",
        "gopher://example.com/",
        "http:/x",
        r"http:\\x",
        r"\\host\share\a.mp3",
        "//host/a",
        r"C:\a.mp3",
        "C:/a.mp3",
        "relative",
        "javascript:void(0)",
        "http:///x",
        "http://user:pw@x.com/",
        "http://@x.com",
        "http://ex%61mple.com/",
        "http://x.com:0/",
        "http://x.com:65536",
        "http://x.com:+80",
        "http://x.com:25",
        "http://x.com:6000",
        "http://x.com:00025",
        "http://x.com:",
        "http://x.com:80:99",
        " http://x.com",
        "http://x.com/ice cast",
        "http://x.com/\r\nFake:yes",
        "http://x.com/\u{85}",
        "http://x.com/path#\0",
        r"http://x.com/x\y",
        "http://x.com/%",
        "http://x.com/?q=%fg",
        "http://x.com/<tag>",
        "http://[::",
        "http://[2606:4700::1]suffix",
        "http://2606:4700::1",
        "http://[8.8.8.8]",
        "http://x..com",
        "http://.x.com",
        "http://x.com..",
        "http://-x.com",
        "http://x-.com",
        "http://x_com.arpa",
    ] {
        assert!(open(s, &Mock::new(&[])).is_err(), "{s:?}");
    }
    let mock = Mock::new(&[PUBLIC]);
    let target = open("HTTP://Example.com:8000/s", &mock).unwrap();
    assert_eq!(target.url().host(), "example.com");
    assert_eq!(target.url().port(), 8000);
    assert!(!target.url().tls());
    assert_eq!(target.url().request_target(), "/s");
    assert_eq!(target.url().to_string(), "http://example.com:8000/s");
    assert_eq!(*mock.calls.borrow(), ["example.com."]);
    assert!(StreamUrl::parse("http://x.com:65535").is_ok());
}

#[test]
fn fetch_bad_ports_including_range_edges() {
    for p in [
        1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101,
        102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389,
        427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636,
        989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665,
        6666, 6667, 6668, 6669, 6679, 6697, 10080,
    ] {
        assert_eq!(
            StreamUrl::parse(&format!("https://x.com:{p}")),
            Err(UrlError::Port)
        );
    }
    for p in [2, 24, 80, 443, 8000, 8443, 6664, 6670] {
        assert!(StreamUrl::parse(&format!("https://x.com:{p}")).is_ok());
    }
}

#[test]
fn url_dns_label_and_join_length_caps() {
    let base = "https://radio.example/";
    let exact = format!("{base}{}", "a".repeat(MAX_URL_BYTES - base.len()));
    assert!(StreamUrl::parse(&exact).is_ok());
    assert_eq!(StreamUrl::parse(&(exact + "b")), Err(UrlError::Length));
    assert!(StreamUrl::parse(&format!("{base}{}", "x".repeat(3072))).is_err());
    let label = "a".repeat(63);
    let host = format!("{label}.{label}.{label}.{}", "b".repeat(61));
    assert!(StreamUrl::parse(&format!("http://{host}./")).is_ok());
    for too_long in [format!("{host}b"), format!("{label}a.org")] {
        assert_eq!(
            StreamUrl::parse(&format!("http://{too_long}/")),
            Err(UrlError::Host)
        );
    }
    let location = "x".repeat(2048);
    assert_eq!(
        StreamUrl::parse(base).unwrap().join(&location),
        Err(UrlError::Length)
    );
}

#[test]
fn local_names_and_odd_numeric_spellings_never_reach_dns() {
    for h in [
        "localhost",
        "LOCALHOST.",
        "a.localhost",
        "bare",
        "host.local",
        "A.Internal.",
        "home.arpa",
        "a.home.arpa",
        "a.b.home.arpa.",
        "127.1",
        "127.0.1",
        "0x7f.0.0.1",
        "0x7f000001",
        "2130706433",
        "0177.0.0.1",
        "017700000001",
        "0",
        "%31%32%37.0.0.1",
        "10.1",
        "192.168.1",
        "0x08.8.8.8",
        "008.008.008.008",
        "8.8.8.8.",
        "134744072",
        "8.8.8.256",
        "a.0x7f",
        "127。0。0。1",
    ] {
        assert!(
            open(&format!("http://{h}/"), &Mock::new(&[])).is_err(),
            "{h}"
        );
    }
}

#[test]
fn ipv4_special_ranges_are_refused_as_literals_and_answers() {
    for h in [
        "0.0.0.0",
        "0.255.255.255",
        "10.0.0.1",
        "127.0.0.1",
        "100.64.0.1",
        "100.127.255.255",
        "169.254.169.254",
        "172.16.0.1",
        "172.31.255.255",
        "192.0.0.10",
        "192.0.2.1",
        "192.88.99.1",
        "192.168.1.1",
        "198.18.0.1",
        "198.19.255.255",
        "198.51.100.1",
        "203.0.113.1",
        "224.0.0.1",
        "239.255.255.255",
        "240.0.0.1",
        "255.255.255.255",
    ] {
        assert_eq!(
            StreamUrl::parse(&format!("https://{h}/")),
            Err(UrlError::NonPublic),
            "{h}"
        );
        assert_eq!(
            open("https://radio.example", &Mock::new(&[&[h]])).unwrap_err(),
            UrlError::NonPublic,
            "{h}"
        );
    }
    for h in [
        "8.8.8.8",
        "100.63.255.255",
        "100.128.0.0",
        "172.15.255.255",
        "172.32.0.0",
        "198.20.0.1",
    ] {
        let target = open(&format!("https://{h}/"), &Mock::new(&[])).unwrap();
        assert_eq!(
            target.addrs().first().unwrap().socket_addr(),
            format!("{h}:443").parse().unwrap()
        );
    }
}

#[test]
fn cloud_metadata_and_platform_addresses_are_refused() {
    for (ip, literal) in [
        ("168.63.129.16", "168.63.129.16"), // Azure platform
        ("169.254.169.254", "169.254.169.254"), // Cloud IMDS
        ("169.254.169.253", "169.254.169.253"), // AWS DNS
        ("169.254.169.123", "169.254.169.123"), // AWS Time Sync
        ("169.254.170.2", "169.254.170.2"), // AWS container endpoint
        ("192.0.0.192", "192.0.0.192"), // Oracle Compute Classic
        ("100.100.100.200", "100.100.100.200"), // Alibaba IMDS
        ("fd00:ec2::254", "[fd00:ec2::254]"), // AWS IPv6 IMDS
        ("fd20:ce::254", "[fd20:ce::254]"), // Google Cloud IPv6 IMDS
    ] {
        assert_eq!(StreamUrl::parse(&format!("https://{literal}/")), Err(UrlError::NonPublic));
        let mock = Mock::new(&[&["8.8.8.8", ip]]);
        assert_eq!(open("https://radio.example", &mock).unwrap_err(), UrlError::NonPublic);
    }
    for ip in ["168.63.129.15", "168.63.129.17"] {
        assert!(open("https://radio.example", &Mock::new(&[&[ip]])).is_ok());
    }
}

#[test]
fn assigned_public_ipv4_and_ipv6_are_refused_as_answers_and_literals() {
    for (ip, literal, prefix) in [
        ("8.8.8.8", "8.8.8.8", 32),
        ("2606:4700::1", "[2606:4700::1]", 128),
        ("8.8.8.8", "8.8.8.8", 128),
    ] {
        let mut mock = Mock::new(&[&["93.184.216.34", ip], &["93.184.216.34"]]);
        assert!(open(&format!("https://{literal}"), &mock).is_ok());
        let local = if ip == "8.8.8.8" && prefix == 128 {
            "::ffff:8.8.8.8"
        } else {
            ip
        };
        mock.local.push((local.parse().unwrap(), prefix));
        for url in ["https://radio.example".to_owned(), format!("https://{literal}")] {
            assert_eq!(open(&url, &mock).unwrap_err(), UrlError::NonPublic);
        }
        assert!(open("https://radio.example", &mock).is_ok());
        assert_eq!(*mock.calls.borrow(), ["radio.example.", "radio.example."]);
    }
}

#[test]
fn assigned_public_subnets_refuse_neighbours_but_allow_off_link_addresses() {
    for (local, prefix, neighbour, literal, off_link) in [
        ("8.8.8.130", 25, "8.8.8.129", "8.8.8.129", "8.8.8.127"),
        (
            "2606:4700:1:2::42",
            64,
            "2606:4700:1:2::1",
            "[2606:4700:1:2::1]",
            "2606:4700:1:3::1",
        ),
        ("::ffff:8.8.8.130", 121, "8.8.8.129", "8.8.8.129", "8.8.8.127"),
    ] {
        let mut mock = Mock::new(&[&[off_link, neighbour], &[off_link]]);
        mock.local.push((local.parse().unwrap(), prefix));
        assert_eq!(open("https://radio.example", &mock).unwrap_err(), UrlError::NonPublic);
        assert_eq!(open(&format!("https://{literal}"), &mock).unwrap_err(), UrlError::NonPublic);
        assert_eq!(
            open("https://radio.example", &mock).unwrap().addrs()[0].socket_addr().ip(),
            off_link.parse::<IpAddr>().unwrap()
        );
    }
}

#[test]
fn unavailable_interface_prefixes_fail_closed() {
    struct Unavailable;
    impl Resolver for Unavailable {
        fn local_addresses(&self, report: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
            report("1.1.1.1".parse().unwrap(), 32);
            Err(UrlError::LocalAddresses)
        }

        fn resolve(&self, _: &str, _: Instant, _: &mut dyn FnMut(IpAddr)) -> Result<(), UrlError> {
            unreachable!("a literal needs no DNS answer")
        }
    }

    let url = "https://8.8.8.8";
    assert_eq!(open(url, &Unavailable).unwrap_err(), UrlError::LocalAddresses);
    let mut mock = Mock::new(&[]);
    mock.local.push(("1.1.1.1".parse().unwrap(), 33));
    assert_eq!(open(url, &mock).unwrap_err(), UrlError::LocalAddresses);
}

#[test]
fn ipv6_special_ranges_transitions_and_zones() {
    for h in [
        "::1",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:7f00:1",
        "::127.0.0.1",
        "64:ff9b::a00:1",
        "2002:c0a8:101::",
        "::ffff:8.8.8.8",
        "::8.8.8.8",
        "64:ff9b::808:808",
        "64:ff9b:1::1",
        "2002:0808:0808::",
        "2001::1",
        "2001:2::1",
        "2001:db8::1",
        "3fff:fff::1",
        "100::1",
        "fc00::1",
        "fd12::1",
        "fe80::1",
        "fec0::1",
        "ff02::1",
    ] {
        assert_eq!(
            StreamUrl::parse(&format!("http://[{h}]/")),
            Err(UrlError::NonPublic),
            "{h}"
        );
        assert_eq!(
            open("http://radio.example", &Mock::new(&[&[h]])).unwrap_err(),
            UrlError::NonPublic,
            "{h}"
        );
    }
    for h in ["fe80::1%25eth0", "2606:4700::1%eth0"] {
        assert!(StreamUrl::parse(&format!("http://[{h}]/")).is_err());
    }
    let v6 = open("HTTPS://[2606:4700:0:0::1]:443", &Mock::new(&[])).unwrap();
    assert_eq!(v6.url().to_string(), "https://[2606:4700::1]/");
    assert_eq!(v6.url().host(), "2606:4700::1");
    assert_eq!(
        v6.addrs().first().unwrap().socket_addr(),
        "[2606:4700::1]:443".parse().unwrap()
    );
}

#[test]
fn idna_normalizes_before_policy_dns_http_and_tls() {
    for (raw, ascii) in [
        ("BÜCHER.Example.", "xn--bcher-kva.example"),
        ("bu\u{308}cher。EXAMPLE", "xn--bcher-kva.example"),
        ("XN--BCHER-KVA.Example", "xn--bcher-kva.example"),
        ("例え.テスト", "xn--r8jz45g.xn--zckzah"),
        ("مثال.example", "xn--mgbh0fb.example"),
        ("ΑΣ.example", "xn--mxa0b.example"),
        ("faß.example", "xn--fa-hia.example"),
    ] {
        let mock = Mock::new(&[PUBLIC]);
        let target = open(&format!("https://{raw}/"), &mock).unwrap();
        assert_eq!(target.url().host(), ascii);
        assert_eq!(target.url().authority(), ascii);
        assert_eq!(*mock.calls.borrow(), [format!("{ascii}.")]);
        assert_eq!(
            StreamUrl::parse(&target.url().to_string()).unwrap(),
            *target.url()
        );
    }
    for h in [
        "radio。LOCALHOST",
        "a。home。arpa",
        "K.local",
        "😀.com",
        "xn--.com",
        "xn--abc-.com",
        "xn--a.com",
        "xn--zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz.com",
        "\u{301}a.com",
        "a\u{202e}b.com",
        "a\u{200d}b.com",
        "aא.com",
        "אa.com",
        "1.مثال",
    ] {
        assert!(
            open(&format!("https://{h}/"), &Mock::new(&[])).is_err(),
            "{h}"
        );
    }
}

#[test]
fn whole_dns_answer_must_pass_including_the_last_record() {
    for answers in [
        vec!["93.184.216.34", "10.0.0.1"],
        vec!["10.0.0.1", "93.184.216.34"],
        vec!["93.184.216.34", "fd00::1"],
        vec!["127.0.0.1"],
    ] {
        assert_eq!(
            open("http://127.0.0.1.nip.io/s", &Mock::new(&[&answers])).unwrap_err(),
            UrlError::NonPublic
        );
    }
    assert_eq!(
        open("http://radio.example", &Mock::new(&[&[]])).unwrap_err(),
        UrlError::Dns
    );
    assert!(open(
        "http://radio.example",
        &Mock::new(&[&vec!["8.8.8.8"; MAX_DNS_ADDRS]])
    )
    .is_ok());
    assert_eq!(
        open(
            "http://radio.example",
            &Mock::new(&[&vec!["8.8.8.8"; MAX_DNS_ADDRS + 1]])
        )
        .unwrap_err(),
        UrlError::TooManyAddresses
    );
}

#[test]
fn transport_uses_pinned_addresses_and_the_next_open_resolves_again() {
    fn connect_fixture(addr: CheckedAddr) -> SocketAddr {
        addr.socket_addr()
    }
    let mock = Mock::new(&[PUBLIC, &["10.0.0.1"]]);
    let target = open("http://radio.example:8000", &mock).unwrap();
    let connected: Vec<_> = target
        .addrs()
        .iter()
        .copied()
        .map(connect_fixture)
        .collect();
    assert_eq!(
        connected,
        vec![
            "93.184.216.34:8000".parse::<SocketAddr>().unwrap(),
            "[2606:4700::1]:8000".parse().unwrap()
        ]
    );
    assert_eq!(mock.calls.borrow().len(), 1);
    assert_eq!(
        target.redirect("/next", &mock).unwrap_err(),
        UrlError::NonPublic
    );
    assert_eq!(mock.calls.borrow().len(), 2);
}

#[test]
fn timeout_or_partial_dns_error_refuses_the_target() {
    struct Timeout(Instant);
    impl Resolver for Timeout {
        fn local_addresses(&self, _: &mut dyn FnMut(IpAddr, u8)) -> Result<(), UrlError> {
            Ok(())
        }

        fn resolve(
            &self,
            _: &str,
            deadline: Instant,
            report: &mut dyn FnMut(IpAddr),
        ) -> Result<(), UrlError> {
            let budget = Duration::from_secs(3);
            assert!(self.0 + budget <= deadline && deadline <= Instant::now() + budget);
            report("8.8.8.8".parse().unwrap());
            Err(UrlError::Timeout)
        }
    }
    assert_eq!(
        open("https://radio.example/", &Timeout(Instant::now())).unwrap_err(),
        UrlError::Timeout
    );
}

#[test]
fn relative_locations_queries_fragments_and_dot_segments() {
    let base = StreamUrl::parse("https://Example.COM.:443/a/b/live?old=1#old").unwrap();
    for (location, request) in [
        ("next", "/a/b/next"),
        ("../live.m3u?sig=%2F", "/a/live.m3u?sig=%2F"),
        ("../../../up", "/up"),
        (".", "/a/b/"),
        ("..", "/a/"),
        ("/x//y/../.", "/x//"),
        ("?new=/../", "/a/b/live?new=/../"),
        ("?", "/a/b/live?"),
        ("#title", "/a/b/live?old=1"),
        ("", "/a/b/live?old=1"),
        ("/x%2Fy?x=a+b#frag", "/x%2Fy?x=a+b"),
        ("./a:b", "/a/b/a:b"),
    ] {
        let joined = base.join(location).unwrap();
        assert_eq!(joined.request_target(), request, "{location:?}");
        assert_eq!(joined.authority(), "example.com");
    }
    assert_eq!(
        base.join("//CDN.example:8080/live").unwrap().to_string(),
        "https://cdn.example:8080/live"
    );
}

#[test]
fn recheck_each_redirect_and_refuse_https_to_http() {
    let mock = Mock::new(&[PUBLIC, PUBLIC, PUBLIC, &["10.1.2.3"]]);
    let base = open("https://radio.example/a/live", &mock).unwrap();
    for bad in [
        "http://127.1/",
        "file:///etc/passwd",
        r"\\host\share",
        "//localhost/private",
    ] {
        assert!(base.redirect(bad, &mock).is_err(), "{bad}");
    }
    let rel = base.redirect("../next", &mock).unwrap();
    assert_eq!(rel.url().request_target(), "/next");
    assert_eq!(
        rel.redirect("hTtP://cdn.example/live?sig=x", &mock).unwrap_err(),
        UrlError::Downgrade
    );
    assert_eq!(mock.calls.borrow().len(), 2);
    let https = rel.redirect("https://cdn.example/live", &mock).unwrap();
    assert!(https.url().tls());
    assert_eq!(https.redirect_count(), 2);
    assert_eq!(
        https.redirect("//other.example/live", &mock).unwrap_err(),
        UrlError::NonPublic
    );
    assert_eq!(
        *mock.calls.borrow(),
        [
            "radio.example.",
            "radio.example.",
            "cdn.example.",
            "other.example."
        ]
    );
}

#[test]
fn sixth_redirect_and_revisiting_a_url_are_refused() {
    let mock = Mock::new(&[]);
    let mut target = open("https://8.8.8.8/start", &mock).unwrap();
    for location in ["#frag", "HTTPS://8.8.8.8:443/x/../start", ""] {
        assert_eq!(
            target.redirect(location, &mock).unwrap_err(),
            UrlError::RedirectLoop
        );
    }
    for i in 1..=5 {
        target = target.redirect(&format!("/{i}"), &mock).unwrap();
        if i == 1 {
            assert_eq!(
                target.redirect("/start", &mock).unwrap_err(),
                UrlError::RedirectLoop
            );
        }
    }
    assert_eq!(target.redirect_count(), MAX_REDIRECTS);
    assert_eq!(
        target.redirect("/6", &mock).unwrap_err(),
        UrlError::TooManyRedirects
    );
}

#[test]
fn playlist_entry_and_segment_urls_use_the_same_boundary() {
    // S2 extracts the raw values and enforces playlist depth, item and encryption limits.
    let base = StreamUrl::parse("https://8.8.8.8/playlists/list").unwrap();
    let mock = Mock::new(&[]);
    for entry in [
        "file:///etc/passwd",
        r"\\host\share\x",
        "http://10.0.0.1/segment.ts",
    ] {
        assert!(base.join(entry).and_then(|url| url.check(&mock)).is_err());
    }
    let next = ["http://192.168.1.1/live", "../public"]
        .iter()
        .find_map(|entry| base.join(entry).and_then(|url| url.check(&mock)).ok())
        .unwrap();
    assert_eq!(next.url().to_string(), "https://8.8.8.8/public");
}
