pub(super) const POSE_QUEUE_LIMIT: usize = 8;

pub(super) fn pose_valid(lat: f64, lon: f64) -> bool {
    (-90.0..=90.0).contains(&lat) && (-180.0..=180.0).contains(&lon)
}

pub(super) fn pose_bearing(east: f64, north: f64) -> Option<f64> {
    // The last bit of the norm can decide whether a bearing exists. Use
    // the same vector norm as math.hypot and the same atan2 as dmath.
    (crate::py_hypot(east, north) >= 0.5)
        .then(|| (libm::atan2(east, north).to_degrees() + 360.0) % 360.0)
}

#[cfg(test)]
mod pose_tests {
    use super::*;

    #[test]
    fn finite_coordinates_include_the_boundary() {
        assert!(pose_valid(-90.0, 180.0));
        assert!(pose_valid(90.0, -180.0));
        assert!(!pose_valid(90.0001, 0.0));
        assert!(!pose_valid(0.0, -180.0001));
        assert!(!pose_valid(f64::NAN, 0.0));
        assert!(!pose_valid(0.0, f64::INFINITY));
    }

    #[test]
    fn rounded_norm_decides_the_cutoff() {
        assert_eq!(pose_bearing(0.0, 0.0), None);
        assert_eq!(pose_bearing(0.49999999999999994, 0.0), None);
        assert_eq!(pose_bearing(0.5, 0.0), Some(90.0));
        // libm::hypot rounds one bit lower than CPython on this input.
        assert!(pose_bearing(0.00015, 0.49999997749999947).is_some());
        assert_eq!(pose_bearing(f64::NAN, 0.0), None);
        assert!(pose_bearing(f64::NAN, f64::INFINITY).unwrap().is_nan());
    }

    #[test]
    fn velocity_is_clockwise_from_north() {
        assert_eq!(pose_bearing(-0.0, 1.0).unwrap().to_bits(), 0);
        assert_eq!(pose_bearing(0.0, -1.0), Some(180.0));
        assert_eq!(pose_bearing(-1.0, 0.0), Some(270.0));
        assert_eq!(pose_bearing(3.0, 4.0), Some(36.86989764584405));
    }
}

// Latin-1 HTTP input. Python also treats the four ASCII separators as spaces.
fn http_trim(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
}

pub(super) fn http_local(host: &str, port: u16) -> bool {
    let Some((name, supplied)) = http_trim(host).split_once(':') else {
        return false;
    };
    (name == "127.0.0.1" || name.eq_ignore_ascii_case("localhost")) && supplied == port.to_string()
}

pub(super) fn http_headers(status: &str, ctype: &str) -> String {
    format!("HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n")
}

pub(super) fn http_cors(origin: &str) -> String {
    format!("Access-Control-Allow-Origin: {origin}\r\nVary: Origin\r\n")
}

pub(super) fn http_length(size: usize) -> String {
    format!("Content-Length: {size}\r\nConnection: close\r\n")
}

pub(super) struct HttpRequest<'a> {
    pub host: Option<&'a str>,
    pub origin: &'a str,
    method: &'a str,
    path: &'a str,
}

pub(super) enum HttpRoute {
    Reply(&'static str, &'static str),
    Info,
    Pose,
    Stream,
}

pub(super) fn http_request(head: &str) -> HttpRequest<'_> {
    let mut lines = head.split("\r\n");
    let mut parts = lines.next().unwrap_or_default().split(' ');
    let (method, path) = match (parts.next(), parts.next(), parts.next()) {
        (Some(m), Some(p), Some(_)) => (m, p.split('?').next().unwrap_or_default()),
        _ => ("", ""),
    };
    // Only these two fields are consumed. Like dict assignment, keep the last.
    let mut host = None;
    let mut origin = "";
    for line in lines {
        let (k, v) = line.split_once(':').unwrap_or((line, ""));
        let key = http_trim(k);
        if key.eq_ignore_ascii_case("host") {
            host = Some(http_trim(v));
        } else if key.eq_ignore_ascii_case("origin") {
            origin = http_trim(v);
        }
    }
    HttpRequest {
        method,
        path,
        host,
        origin,
    }
}

impl HttpRequest<'_> {
    pub(super) fn route<E>(
        &self,
        allowed: impl FnOnce(Option<&str>) -> Result<bool, E>,
        full: impl FnOnce() -> Result<bool, E>,
    ) -> Result<HttpRoute, E> {
        use HttpRoute::*;
        Ok(if self.method.is_empty() {
            Reply("400 Bad Request", r#"{"error": "bad request"}"#)
        } else if !allowed(self.host)? {
            Reply("403 Forbidden", r#"{"error": "forbidden"}"#)
        } else if self.method != "GET" {
            Reply("405 Method Not Allowed", r#"{"error": "GET only"}"#)
        } else {
            match self.path {
                "/v1/info" => Info,
                "/v1/pose" => Pose,
                "/v1/stream" if full()? => Reply(
                    "503 Service Unavailable",
                    r#"{"error": "too many streams"}"#,
                ),
                "/v1/stream" => Stream,
                _ => Reply("404 Not Found", r#"{"error": "not found"}"#),
            }
        })
    }
}

#[cfg(test)]
mod http_tests {
    use super::*;
    #[test]
    fn last_host_wins_before_query_routing() {
        let r = http_request(
            "GET /v1/stream?x HTTP\r\nHost: evil\r\nHoSt: LOCALHOST:1234\r\nOrigin: café\r\n",
        );
        assert_eq!(r.origin, "café");
        let result = r.route::<()>(|h| Ok(http_local(h.unwrap(), 1234)), || Ok(false));
        assert!(matches!(result, Ok(HttpRoute::Stream)));
        assert!(!http_local("localhost:01234", 1234));
        assert!(http_local("\u{1c}127.0.0.1:1234\u{85}", 1234));
    }
    #[test]
    fn reject_missing_method_before_host() {
        let result = http_request("POST /").route::<()>(|_| panic!(), || panic!());
        assert!(matches!(result, Ok(HttpRoute::Reply("400 Bad Request", _))));
    }
}

pub(super) fn stream_host(lan: bool) -> &'static str {
    if lan {
        "0.0.0.0"
    } else {
        "127.0.0.1"
    }
}

pub(super) const STREAM_HEARTBEAT: &[u8] = b": keep-alive\n\n";
pub(super) const STREAM_PREFIX: &[u8] = b"data: ";
pub(super) const STREAM_SUFFIX: &[u8] = b"\n\n";

#[derive(Debug, PartialEq, Eq)]
pub(super) enum StreamEvent {
    Data,
    Heartbeat,
    End,
}

// A queued update wins even when the client closed at the same instant.
// Only an unfulfilled queue read needs cancelling and a disconnect check.
pub(super) fn stream_event<E>(
    ready: bool,
    cancel_and_check: impl FnOnce() -> Result<bool, E>,
) -> Result<StreamEvent, E> {
    Ok(if ready {
        StreamEvent::Data
    } else if cancel_and_check()? {
        StreamEvent::End
    } else {
        StreamEvent::Heartbeat
    })
}

#[cfg(test)]
mod stream_tests {
    use super::*;

    #[test]
    fn stream_bind_and_wire() {
        assert_eq!(stream_host(false), "127.0.0.1");
        assert_eq!(stream_host(true), "0.0.0.0");
        assert_eq!(STREAM_HEARTBEAT, b": keep-alive\n\n");
        assert_eq!(
            [STREAM_PREFIX, b"{}", STREAM_SUFFIX].concat(),
            b"data: {}\n\n"
        );
    }

    #[test]
    fn stream_race() {
        use StreamEvent::*;
        assert_eq!(stream_event(true, || Err(())), Ok(Data));
        assert_eq!(stream_event(false, || Ok::<_, ()>(true)), Ok(End));
        assert_eq!(stream_event(false, || Ok::<_, ()>(false)), Ok(Heartbeat));
        assert_eq!(stream_event(false, || Err("cancel")), Err("cancel"));
    }
}
