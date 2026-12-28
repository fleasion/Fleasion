//! Async multi-threaded TCP/CONNECT relay server powered by Tokio

use std::io;
use std::net::SocketAddr;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::thread::JoinHandle;
use std::time::Duration;

use tokio::io::{AsyncReadExt, AsyncWriteExt, copy_bidirectional};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::oneshot;

use super::{extract_connect_target, parse_http_head};

const HEAD_BUFFER_LIMIT: usize = 64 * 1024;
const HEAD_READ_TIMEOUT: Duration = Duration::from_secs(15);

/// Counters shared between the Tokio runtime and Python callers
#[derive(Debug, Default)]
pub struct ProxyStats {
    pub active_connections: AtomicUsize,
    pub total_connections: AtomicU64,
    pub bytes_relayed: AtomicU64,
}

/// Snapshot of live proxy counters
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StatsSnapshot {
    pub active_connections: usize,
    pub total_connections: u64,
    pub bytes_relayed: u64,
}

/// Multi-threaded Rust HTTP CONNECT relay server running off Python's GIL
pub struct RustProxyServer {
    bound_addr: SocketAddr,
    running: Arc<AtomicBool>,
    stats: Arc<ProxyStats>,
    shutdown_tx: Option<oneshot::Sender<()>>,
    thread: Option<JoinHandle<()>>,
}

impl RustProxyServer {
    /// Bind on `bind_addr` (e.g. `127.0.0.1:0`) and start accepting on a Tokio runtime
    pub fn start(bind_addr: &str) -> io::Result<Self> {
        let std_listener = std::net::TcpListener::bind(bind_addr)?;
        std_listener.set_nonblocking(true)?;
        let bound_addr = std_listener.local_addr()?;

        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_io()
            .enable_time()
            .thread_name("fleasion-rust-proxy")
            .build()?;

        let running = Arc::new(AtomicBool::new(true));
        let stats = Arc::new(ProxyStats::default());
        let (shutdown_tx, mut shutdown_rx) = oneshot::channel::<()>();

        let running_task = Arc::clone(&running);
        let stats_task = Arc::clone(&stats);

        let thread = std::thread::Builder::new()
            .name("fleasion-proxy-rt".to_owned())
            .spawn(move || {
                runtime.block_on(async move {
                    let listener = match TcpListener::from_std(std_listener) {
                        Ok(l) => l,
                        Err(_) => {
                            running_task.store(false, Ordering::Release);
                            return;
                        }
                    };
                    loop {
                        tokio::select! {
                            _ = &mut shutdown_rx => break,
                            accepted = listener.accept() => {
                                let (stream, _) = match accepted {
                                    Ok(pair) => pair,
                                    Err(_) => continue,
                                };
                                let stats_conn = Arc::clone(&stats_task);
                                tokio::spawn(async move {
                                    handle_client(stream, stats_conn).await;
                                });
                            }
                        }
                    }
                    running_task.store(false, Ordering::Release);
                });
            })?;

        return Ok(Self {
            bound_addr,
            running,
            stats,
            shutdown_tx: Some(shutdown_tx),
            thread: Some(thread),
        });
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.bound_addr
    }

    pub fn port(&self) -> u16 {
        self.bound_addr.port()
    }

    pub fn is_running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }

    pub fn stats(&self) -> StatsSnapshot {
        StatsSnapshot {
            active_connections: self.stats.active_connections.load(Ordering::Relaxed),
            total_connections: self.stats.total_connections.load(Ordering::Relaxed),
            bytes_relayed: self.stats.bytes_relayed.load(Ordering::Relaxed),
        }
    }

    /// Signal the accept loop to exit and join the runtime thread
    pub fn stop(&mut self) {
        if let Some(tx) = self.shutdown_tx.take() {
            let _ = tx.send(());
        }
        if let Some(handle) = self.thread.take() {
            let _ = handle.join();
        }
        self.running.store(false, Ordering::Release);
    }
}

impl Drop for RustProxyServer {
    fn drop(&mut self) {
        self.stop();
    }
}

async fn handle_client(mut client: TcpStream, stats: Arc<ProxyStats>) {
    stats.total_connections.fetch_add(1, Ordering::Relaxed);
    stats.active_connections.fetch_add(1, Ordering::Relaxed);

    let _ = client.set_nodelay(true);
    let _ = relay_connect(&mut client, &stats).await;

    stats.active_connections.fetch_sub(1, Ordering::Relaxed);
}

async fn relay_connect(client: &mut TcpStream, stats: &ProxyStats) -> io::Result<()> {
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];

    let head = loop {
        let read = tokio::time::timeout(HEAD_READ_TIMEOUT, client.read(&mut chunk))
            .await
            .map_err(|_| io::Error::new(io::ErrorKind::TimedOut, "header read timeout"))??;
        if read == 0 {
            return Ok(());
        }
        buf.extend_from_slice(&chunk[..read]);
        if buf.len() > HEAD_BUFFER_LIMIT {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "HTTP header block too large",
            ));
        }
        match parse_http_head(&buf) {
            Ok(head) => break head,
            Err(super::ProxyError::Incomplete) => continue,
            Err(err) => {
                let _ = client
                    .write_all(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                    .await;
                return Err(io::Error::new(io::ErrorKind::InvalidData, err.to_string()));
            }
        }
    };

    if !head.method.eq_ignore_ascii_case("CONNECT") {
        let _ = client
            .write_all(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
            .await;
        return Ok(());
    }

    let Some((host, port)) = extract_connect_target(&head.target) else {
        let _ = client
            .write_all(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            .await;
        return Ok(());
    };

    let mut upstream = match TcpStream::connect((host.as_str(), port)).await {
        Ok(stream) => stream,
        Err(_) => {
            let _ = client
                .write_all(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                .await;
            return Ok(());
        }
    };
    let _ = upstream.set_nodelay(true);

    client
        .write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        .await?;

    if head.body_offset < buf.len() {
        upstream.write_all(&buf[head.body_offset..]).await?;
    }

    let (tx, rx) = copy_bidirectional(client, &mut upstream).await?;
    stats
        .bytes_relayed
        .fetch_add(tx.saturating_add(rx), Ordering::Relaxed);
    return Ok(());
}
