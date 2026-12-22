//! This is the only network capability of the pinned terrain server.
//! Only rounded forecast cells may leave the process. Keep errors, request
//! URLs and response bodies out of the log and the persistent budget.
mod rate;

use earth_world_host::weather::derive;
use rate::Rate;
use serde_json::Value;
use std::{env, io, path::Path, sync::Arc, time::Duration};
use ureq::{http::Response, tls::TlsConfig, Agent, Body};

const LIMIT: u64 = 256 * 1024;

fn agent() -> Agent {
    // Use the existing radio provider for this preview. No post-quantum
    // key exchange. Review provider and native object provenance before release.
    #[expect(deprecated, reason = "rustls 0.23.49 marks ring as classical TLS only")]
    let tls = TlsConfig::builder()
        .unversioned_rustls_crypto_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .build();
    Agent::config_builder()
        .tls_config(tls)
        .proxy(None)
        .https_only(true)
        .max_redirects(0)
        .http_status_as_error(false)
        .timeout_global(Some(Duration::from_secs(10)))
        .max_response_header_size(16 * 1024)
        // Avoid retaining TLS buffers or stale sockets between refreshes.
        .max_idle_connections(0)
        .user_agent(format!(
            "BeamNG.Earth/{} (+https://github.com/TecnaGamer/BeamNG.Earth)",
            include_str!("../../../../VERSION").trim()
        ))
        .build()
        .new_agent()
}

fn request(
    rate: &mut Rate,
    lat: f64,
    lon: f64,
    history: bool,
    get: impl FnOnce(&str) -> Option<Response<Body>>,
) -> Result<Value, f64> {
    if !(-90.0..=90.0).contains(&lat) || !(-180.0..=180.0).contains(&lon) {
        return Err(0.);
    }
    let (lat, lon) = derive::cell(lat, lon);
    rate.before()?;
    // One attempt per reservation. The tracker schedules the next try.
    let Some(mut response) = get(&derive::url(lat, lon, history)) else {
        return Err(rate.failure(None, None));
    };
    let status = response.status().as_u16();
    if status != 200 {
        let retry = response
            .headers()
            .get("retry-after")
            .and_then(|h| h.to_str().ok());
        return Err(rate.failure(Some(status), retry));
    }
    // Apply the size cap after decompression. Malformed or incomplete
    // forecasts must not displace a driver's last successful observation.
    let data = response
        .body_mut()
        .with_config()
        .limit(LIMIT)
        .read_to_vec()
        .ok()
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).ok())
        .filter(|json| json["error"] != true && json["current"].is_object());
    match data {
        Some(data) => {
            rate.success();
            Ok(data)
        }
        None => Err(rate.failure(None, None)),
    }
}

pub(super) fn provider(
    cache: &Path,
) -> io::Result<impl FnMut(f64, f64) -> Result<Value, f64> + Send + 'static> {
    let mut rate = Rate::new(cache)?;
    let history = env::var("BNE_PUDDLES").is_ok_and(|s| s.trim().eq_ignore_ascii_case("v2"));
    let agent = agent();
    Ok(move |lat, lon| {
        request(&mut rate, lat, lon, history, |url| {
            agent.get(url).call().ok()
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, path::PathBuf};

    fn fixture(name: &str) -> (PathBuf, Rate) {
        let dir = env::temp_dir().join(format!(
            "earth-forecast-{}-{name}-{}",
            std::process::id(),
            super::super::platform::session_id().unwrap()
        ));
        fs::create_dir(&dir).unwrap();
        let rate = Rate::new(&dir).unwrap();
        (dir, rate)
    }

    #[test]
    fn transport_has_no_proxy_redirects_or_implicit_crypto_provider() {
        let client = agent();
        let config = client.config();
        assert!(config.https_only());
        assert!(config.proxy().is_none());
        assert_eq!(config.max_redirects(), 0);
        assert_eq!(config.timeouts().global, Some(Duration::from_secs(10)));
        assert!(!config.tls_config().disable_verification());
        assert!(config
            .tls_config()
            .unversioned_rustls_crypto_provider()
            .is_some());
        assert_eq!(config.max_idle_connections(), 0);
    }

    #[test]
    fn rounded_cell_only_and_no_persistent_pose() {
        let (dir, mut rate) = fixture("success");
        assert!(request(&mut rate, 91., 2., false, |_| panic!()).is_err());
        let result = request(&mut rate, 12.345678, -56.789123, true, |url| {
            assert_eq!(url, derive::url(12.3, -56.8, true));
            Some(Response::new(
                Body::builder().data(r#"{"current":{"temperature_2m":17.5}}"#),
            ))
        })
        .unwrap();
        assert_eq!(result["current"]["temperature_2m"], 17.5);
        let record = fs::read_to_string(dir.join("open-meteo-v1.json")).unwrap();
        assert!(
            !record.contains("latitude")
                && !record.contains("temperature")
                && !record.contains("12.345678")
        );
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn no_retries_or_redirects_on_failure() {
        for code in [301, 429, 503] {
            let (dir, mut rate) = fixture("status");
            let wait = request(&mut rate, 0., 0., false, |_| {
                Some(
                    Response::builder()
                        .status(code)
                        .header("Retry-After", "321")
                        .body(Body::builder().data(""))
                        .unwrap(),
                )
            })
            .unwrap_err();
            if code != 301 {
                assert_eq!(wait, 321.);
                let mut second = Rate::new(&dir).unwrap();
                assert!(request(&mut second, 0., 0., false, |_| panic!()).unwrap_err() > 300.);
            }
            fs::remove_dir_all(dir).unwrap();
        }
    }

    #[test]
    fn missing_invalid_or_oversize_forecasts_are_not_cached() {
        for doc in [
            b"{}".to_vec(),
            br#"{"error":true,"current":{}}"#.to_vec(),
            b"{".to_vec(),
            [br#"{"current":{}}"#.as_slice(), &vec![b' '; LIMIT as usize]].concat(),
        ] {
            let (dir, mut rate) = fixture("reject");
            assert!(request(&mut rate, 0., 0., false, |_| Some(Response::new(
                Body::builder().data(doc)
            )))
            .is_err());
            fs::remove_dir_all(dir).unwrap();
        }
    }
}
