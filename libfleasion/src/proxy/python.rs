//! Python bindings for `libfleasion.proxy`

use std::sync::Mutex;

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;

use super::server::RustProxyServer;
use super::{HostMatcher, HttpHead, ProxyError, StartupHostRouter};

impl From<ProxyError> for PyErr {
    fn from(error: ProxyError) -> Self {
        PyValueError::new_err(error.to_string())
    }
}

#[pyclass(name = "HttpHead", module = "libfleasion.proxy", frozen, get_all)]
#[derive(Clone)]
pub struct PyHttpHead {
    pub method: String,
    pub target: String,
    pub version: String,
    pub headers: Vec<(String, String)>,
    pub body_offset: usize,
}

impl From<HttpHead> for PyHttpHead {
    fn from(head: HttpHead) -> Self {
        Self {
            method: head.method,
            target: head.target,
            version: head.version,
            headers: head.headers,
            body_offset: head.body_offset,
        }
    }
}

#[pymethods]
impl PyHttpHead {
    fn header(&self, name: &str) -> Option<String> {
        super::find_header_value(&self.headers, name).map(str::to_owned)
    }
}

#[pyclass(name = "HostMatcher", module = "libfleasion.proxy", frozen)]
pub struct PyHostMatcher {
    inner: HostMatcher,
}

#[pymethods]
impl PyHostMatcher {
    #[new]
    fn new(patterns: Vec<String>) -> Self {
        Self {
            inner: HostMatcher::new(patterns),
        }
    }

    fn matches(&self, host: &str) -> bool {
        self.inner.matches(host)
    }
}

/// Parse an HTTP/1.x request head ending in `\r\n\r\n`
#[pyfunction]
#[pyo3(name = "parse_http_head")]
fn py_parse_http_head(raw: &[u8]) -> Result<PyHttpHead, ProxyError> {
    super::parse_http_head(raw).map(PyHttpHead::from)
}

/// Parse a `CONNECT host:port` target into `(host, port)`
#[pyfunction]
#[pyo3(name = "extract_connect_target")]
fn py_extract_connect_target(target: &str) -> Option<(String, u16)> {
    super::extract_connect_target(target)
}

#[pyclass(name = "RustProxyServer", module = "libfleasion.proxy")]
pub struct PyRustProxyServer {
    inner: Mutex<Option<RustProxyServer>>,
    port: u16,
}

#[pymethods]
impl PyRustProxyServer {
    #[new]
    #[pyo3(signature = (bind_addr = "127.0.0.1:0"))]
    fn new(bind_addr: &str) -> PyResult<Self> {
        let server =
            RustProxyServer::start(bind_addr).map_err(|err| PyOSError::new_err(err.to_string()))?;
        let port = server.port();
        return Ok(Self {
            inner: Mutex::new(Some(server)),
            port,
        });
    }

    #[getter]
    fn port(&self) -> u16 {
        self.port
    }

    #[getter]
    fn is_running(&self) -> bool {
        self.inner
            .lock()
            .ok()
            .and_then(|guard| guard.as_ref().map(RustProxyServer::is_running))
            .unwrap_or(false)
    }

    fn stats(&self) -> (usize, u64, u64) {
        self.inner
            .lock()
            .ok()
            .and_then(|guard| guard.as_ref().map(RustProxyServer::stats))
            .map_or((0, 0, 0), |s| {
                (s.active_connections, s.total_connections, s.bytes_relayed)
            })
    }

    fn stop(&self) {
        if let Ok(mut guard) = self.inner.lock()
            && let Some(mut server) = guard.take()
        {
            server.stop();
        }
    }
}

#[pyclass(name = "StartupHostRouter", module = "libfleasion.proxy")]
pub struct PyStartupHostRouter {
    inner: Mutex<StartupHostRouter>,
}

#[pymethods]
impl PyStartupHostRouter {
    #[new]
    fn new() -> Self {
        Self {
            inner: Mutex::new(StartupHostRouter::new()),
        }
    }

    fn request_refresh(&self, patterns: Vec<String>) -> bool {
        self.inner
            .lock()
            .map(|mut r| r.request_refresh(patterns))
            .unwrap_or(false)
    }

    fn mark_ready(&self, startup_patterns: Vec<String>) -> bool {
        self.inner
            .lock()
            .map(|mut r| r.mark_ready(startup_patterns))
            .unwrap_or(false)
    }

    fn matches(&self, host: &str) -> bool {
        self.inner.lock().map(|r| r.matches(host)).unwrap_or(false)
    }

    #[getter]
    fn refresh_pending(&self) -> bool {
        self.inner
            .lock()
            .map(|r| r.refresh_pending())
            .unwrap_or(false)
    }
}

#[pymodule(submodule, module = "libfleasion")]
pub mod proxy {
    #[pymodule_export]
    use super::{
        PyHostMatcher, PyHttpHead, PyRustProxyServer, PyStartupHostRouter,
        py_extract_connect_target, py_parse_http_head,
    };
}
