//! Core proxy HTTP parsing, host matching, and async relay server in Rust

pub mod server;

#[cfg(feature = "python")]
pub mod python;

#[cfg(test)]
mod tests;

/// A parsed HTTP/1.x request head (request line + headers + byte offset of body)
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HttpHead {
    pub method: String,
    pub target: String,
    pub version: String,
    pub headers: Vec<(String, String)>,
    pub body_offset: usize,
}

/// Errors returned while parsing an HTTP/1.x request head
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ProxyError {
    Incomplete,
    Invalid(&'static str),
}

impl std::fmt::Display for ProxyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Incomplete => f.write_str("incomplete HTTP head"),
            Self::Invalid(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for ProxyError {}

/// Parse an HTTP/1.x request head ending in `\r\n\r\n`
pub fn parse_http_head(raw: &[u8]) -> Result<HttpHead, ProxyError> {
    let header_end = memchr::memmem::find(raw, b"\r\n\r\n").ok_or(ProxyError::Incomplete)?;
    let head_bytes = &raw[..header_end];
    let head_str = std::str::from_utf8(head_bytes)
        .map_err(|_| ProxyError::Invalid("HTTP head is not valid UTF-8"))?;

    let mut lines = head_str.split("\r\n");
    let request_line = lines
        .next()
        .ok_or(ProxyError::Invalid("missing HTTP request line"))?;
    let mut parts = request_line.split_whitespace();
    let method = parts
        .next()
        .ok_or(ProxyError::Invalid("missing HTTP method"))?
        .to_owned();
    let target = parts
        .next()
        .ok_or(ProxyError::Invalid("missing HTTP target"))?
        .to_owned();
    let version = parts
        .next()
        .ok_or(ProxyError::Invalid("missing HTTP version"))?
        .to_owned();

    let mut headers = Vec::new();
    for line in lines {
        if line.is_empty() {
            continue;
        }
        let (name, value) = line
            .split_once(':')
            .ok_or(ProxyError::Invalid("malformed HTTP header line"))?;
        headers.push((name.trim().to_owned(), value.trim().to_owned()));
    }

    return Ok(HttpHead {
        method,
        target,
        version,
        headers,
        body_offset: header_end + 4,
    });
}

/// Find the first header value matching `name` case-insensitively
pub fn find_header_value<'a>(headers: &'a [(String, String)], name: &str) -> Option<&'a str> {
    headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case(name))
        .map(|(_, v)| v.as_str())
}

/// Parse a `CONNECT host:port` target into `(host, port)`
pub fn extract_connect_target(target: &str) -> Option<(String, u16)> {
    let trimmed = target.trim();
    if let Some(rest) = trimmed.strip_prefix('[') {
        let (host, port_part) = rest.split_once("]:")?;
        let port = port_part.parse::<u16>().ok()?;
        return Some((host.to_ascii_lowercase(), port));
    }
    let (host, port_str) = trimmed.rsplit_once(':')?;
    if host.is_empty() {
        return None;
    }
    let port = port_str.parse::<u16>().ok()?;
    return Some((host.to_ascii_lowercase(), port));
}

/// Fast host matcher supporting exact domains and `.suffix` wildcards
#[derive(Debug, Clone)]
pub struct HostMatcher {
    exact: Vec<String>,
    suffixes: Vec<String>,
}

impl HostMatcher {
    /// Build a matcher from domain patterns (prefix `.` matches subdomains too)
    pub fn new(patterns: Vec<String>) -> Self {
        let mut exact = Vec::new();
        let mut suffixes = Vec::new();
        for raw in patterns {
            let lower = raw.trim().to_ascii_lowercase();
            if lower.is_empty() {
                continue;
            }
            if let Some(suffix) = lower.strip_prefix('.') {
                if !suffix.is_empty() {
                    suffixes.push(format!(".{suffix}"));
                    exact.push(suffix.to_owned());
                }
            } else {
                exact.push(lower);
            }
        }
        return Self { exact, suffixes };
    }

    /// Return whether `host` matches any configured exact domain or suffix
    pub fn matches(&self, host: &str) -> bool {
        let lower = host.trim().to_ascii_lowercase();
        let bare = lower.split_once(':').map_or(lower.as_str(), |(h, _)| h);
        if self.exact.iter().any(|item| item == bare) {
            return true;
        }
        return self.suffixes.iter().any(|suffix| bare.ends_with(suffix));
    }
}

/// Coordinates host-routing refreshes requested while the proxy is starting up
///
/// Mirrors Python's `ProxyMaster._refresh_after_startup`: if a feature toggle
/// arrives before the listener is marked ready, the update is deferred until
/// startup completes so it is never silently dropped.
#[derive(Debug, Default)]
pub struct StartupHostRouter {
    ready: bool,
    refresh_after_startup: bool,
    active: Option<HostMatcher>,
    pending_patterns: Option<Vec<String>>,
}

impl StartupHostRouter {
    /// Create a router in the starting (not-yet-ready) state
    pub fn new() -> Self {
        Self::default()
    }

    /// Record a desired host-pattern refresh; returns `true` if applied immediately
    pub fn request_refresh(&mut self, patterns: Vec<String>) -> bool {
        if !self.ready {
            self.refresh_after_startup = true;
            self.pending_patterns = Some(patterns);
            return false;
        }
        self.active = Some(HostMatcher::new(patterns));
        self.refresh_after_startup = false;
        return true;
    }

    /// Mark startup complete and return `true` if a deferred refresh was applied
    pub fn mark_ready(&mut self, startup_patterns: Vec<String>) -> bool {
        self.ready = true;
        if self.refresh_after_startup {
            self.refresh_after_startup = false;
            if let Some(pending) = self.pending_patterns.take() {
                self.active = Some(HostMatcher::new(pending));
                return true;
            }
        }
        self.active = Some(HostMatcher::new(startup_patterns));
        return false;
    }

    /// Whether `host` matches the currently active routing table
    pub fn matches(&self, host: &str) -> bool {
        self.active.as_ref().is_some_and(|m| m.matches(host))
    }

    /// Whether a refresh requested during startup is still waiting to be applied
    pub fn refresh_pending(&self) -> bool {
        self.refresh_after_startup
    }
}
