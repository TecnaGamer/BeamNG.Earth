//! Apply the shared decision to the legacy session and Fetcher objects.
//! Keep headers, payload and exceptions on the Python side of the boundary.
use super::reply::{counter, Health, Policy, Reply};
use pyo3::types::{PyBytes, PyBytesMethods, PyDict, PySlice};
use pyo3::{intern, prelude::*};

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn net_classify<'py>(
    py: Python<'py>,
    fetcher: &Bound<'py, PyAny>,
    host: &Bound<'py, PyAny>,
    url: &Bound<'py, PyAny>,
    status: i64,
    headers: &Bound<'py, PyAny>,
    body: &Bound<'py, PyAny>,
    elapsed: f64,
    nbytes: &Bound<'py, PyAny>,
    fault: bool,
    ns: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let policy = host.getattr(intern!(py, "policy"))?;
    let count = |key: &str| {
        fetcher
            .call_method1(intern!(py, "_count"), (host, key))
            .map(|_| ())
    };
    if nbytes.is_none() {
        let length = if body.is_none() { 0 } else { body.len()? };
        fetcher.call_method1(intern!(py, "_count"), (host, "bytes", length))?;
    } else {
        fetcher.call_method1(intern!(py, "_count"), (host, "bytes", nbytes))?;
    }
    count(counter(status))?;
    let rules = Policy {
        binary: policy.getattr(intern!(py, "binary"))?.is_truthy()?,
        redirect_limited: policy
            .getattr(intern!(py, "redirect_limited"))?
            .is_truthy()?,
        slow_ms: policy.getattr(intern!(py, "slow_ms"))?.extract()?,
    };
    // Error responses never inspect content headers or the payload.
    let success = (200..300).contains(&status);
    let ctype = if success && rules.binary {
        Some(headers.call_method1(
            intern!(py, "get"),
            (intern!(py, "content-type"), intern!(py, "")),
        )?)
    } else {
        None
    };
    let prefix;
    let bytes = if !success || !rules.binary || body.is_none() {
        &[][..]
    } else if let Ok(b) = body.cast::<PyBytes>() {
        b.as_bytes()
    } else {
        prefix = body
            .get_item(PySlice::new(py, 0, 64, 1))?
            .extract::<Vec<u8>>()?;
        &prefix
    };
    let mut result = rules.classify(
        status,
        match &ctype {
            Some(v) => v.extract()?,
            None => "",
        },
        bytes,
        elapsed,
        false,
        || -> PyResult<_> {
            let value = headers.call_method1(intern!(py, "get"), ("retry-after",))?;
            let now = fetcher.call_method0(intern!(py, "wall"))?;
            ns.get_item(intern!(py, "parse_retry_after"))?
                .call1((value, now))?
                .extract::<Option<f64>>()
        },
    )?;
    // Thread-local lookup is needed only for HTML returned in place of binary data.
    if let Reply::Html { ref mut missing } = result {
        let local = ns.get_item(intern!(py, "_htmlmiss"))?;
        if let Some(value) = local.getattr_opt(intern!(py, "on"))? {
            *missing = value.is_truthy()?;
        }
    }
    if status == 429 {
        count("s429")?;
    }
    if result.count_as_missing() {
        count("s404")?;
    }
    match result.health() {
        Health::Success => {
            fetcher.call_method1(intern!(py, "_succeeded"), (host,))?;
        }
        Health::Failure => {
            fetcher.call_method1(intern!(py, "_failed"), (host,))?;
        }
        Health::Pause(delay) => {
            let now: f64 = fetcher.call_method0(intern!(py, "clock"))?.extract()?;
            host.getattr(intern!(py, "bucket"))?
                .call_method1(intern!(py, "pause"), (now + delay,))?;
            host.getattr(intern!(py, "breaker"))?
                .call_method1(intern!(py, "trip"), (delay,))?;
            count("trips")?;
            ns.get_item(intern!(py, "log"))?.call_method1(
                "warning",
                (
                    "net: %s answered %d, Retry-After %.0f s: paused",
                    host.getattr(intern!(py, "name"))?,
                    status,
                    delay,
                ),
            )?;
        }
    }

    let (error, detail) = match result {
        Reply::Data | Reply::SlowData | Reply::NotModified => {
            let response = ns.get_item(intern!(py, "Response"))?;
            if result == Reply::NotModified && !body.is_truthy()? {
                return response.call1((status, PyBytes::new(py, b""), headers, elapsed));
            }
            return response.call1((status, body, headers, elapsed));
        }
        Reply::Missing => ("NotFound", format!("HTTP {status}")),
        Reply::Html { .. } => ("HtmlPage", "an HTML page instead of data".to_owned()),
        Reply::Redirect => (
            "RateLimited",
            format!("HTTP {status} redirect (rate limited)"),
        ),
        Reply::Throttled => ("RateLimited", format!("HTTP {status}")),
        Reply::Pause(delay) => (
            "RateLimited",
            format!("HTTP {status}, retry after {delay:.0} s"),
        ),
        Reply::Failed => ("FetchFailed", format!("HTTP {status}")),
    };
    let kwargs = PyDict::new(py);
    if let Reply::Pause(delay) = result {
        kwargs.set_item("retry_after", delay)?;
    }
    kwargs.set_item("status", status)?;
    kwargs.set_item("fault", fault)?;
    let message = format!("{}: {detail}", url.str()?);
    ns.get_item(error)?.call(
        (message, url, host.getattr(intern!(py, "name"))?),
        Some(&kwargs),
    )
}
