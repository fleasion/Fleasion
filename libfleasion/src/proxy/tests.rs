use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};

use super::server::RustProxyServer;
use super::{
    HostMatcher, StartupHostRouter, extract_connect_target, find_header_value, parse_http_head,
};

#[test]
fn parses_http_head_and_headers() {
    let raw = b"GET /v1/asset?id=123 HTTP/1.1\r\nHost: assetdelivery.roblox.com\r\nAccept: */*\r\n\r\nbody";
    let head = parse_http_head(raw).expect("valid HTTP head");
    assert_eq!(head.method, "GET");
    assert_eq!(head.target, "/v1/asset?id=123");
    assert_eq!(head.version, "HTTP/1.1");
    assert_eq!(
        find_header_value(&head.headers, "host"),
        Some("assetdelivery.roblox.com")
    );
    assert_eq!(&raw[head.body_offset..], b"body");
}

#[test]
fn parses_connect_targets() {
    assert_eq!(
        extract_connect_target("assetdelivery.roblox.com:443"),
        Some(("assetdelivery.roblox.com".to_owned(), 443))
    );
    assert_eq!(
        extract_connect_target("[::1]:8443"),
        Some(("::1".to_owned(), 8443))
    );
    assert_eq!(extract_connect_target("invalid"), None);
}

#[test]
fn matches_exact_and_suffix_hosts() {
    let matcher = HostMatcher::new(vec![".roblox.com".to_owned(), "example.test".to_owned()]);
    assert!(matcher.matches("roblox.com"));
    assert!(matcher.matches("assetdelivery.roblox.com:443"));
    assert!(matcher.matches("EXAMPLE.TEST"));
    assert!(!matcher.matches("notroblox.com"));
}

#[test]
fn relays_connect_tunnel_end_to_end() {
    let echo_listener = TcpListener::bind("127.0.0.1:0").expect("bind echo");
    let echo_addr = echo_listener.local_addr().expect("echo addr");
    let echo_thread = std::thread::spawn(move || {
        let (mut stream, _) = echo_listener.accept().expect("accept echo");
        let mut buf = [0u8; 64];
        let n = stream.read(&mut buf).expect("read echo");
        stream.write_all(&buf[..n]).expect("write echo");
    });

    let mut server = RustProxyServer::start("127.0.0.1:0").expect("start proxy");
    let mut client = TcpStream::connect(server.local_addr()).expect("connect proxy");
    let req = format!("CONNECT {echo_addr} HTTP/1.1\r\nHost: {echo_addr}\r\n\r\n");
    client.write_all(req.as_bytes()).expect("send CONNECT");

    let mut resp = [0u8; 64];
    let n = client.read(&mut resp).expect("read CONNECT resp");
    assert!(
        std::str::from_utf8(&resp[..n])
            .unwrap_or("")
            .starts_with("HTTP/1.1 200")
    );

    client
        .write_all(b"ping-from-rust-proxy")
        .expect("send payload");
    let mut echoed = [0u8; 64];
    let en = client.read(&mut echoed).expect("read echoed");
    assert_eq!(&echoed[..en], b"ping-from-rust-proxy");

    drop(client);
    echo_thread.join().expect("echo join");
    let stats = server.stats();
    assert_eq!(stats.total_connections, 1);
    server.stop();
    assert!(!server.is_running());
}

#[test]
fn applies_feature_change_made_during_startup() {
    let mut router = StartupHostRouter::new();
    assert!(!router.request_refresh(vec![
        "users.roblox.com".to_owned(),
        "assetdelivery.roblox.com".to_owned()
    ]));
    assert!(router.refresh_pending());

    let applied_deferred = router.mark_ready(vec!["assetdelivery.roblox.com".to_owned()]);
    assert!(applied_deferred);
    assert!(!router.refresh_pending());
    assert!(router.matches("users.roblox.com"));
    assert!(router.matches("assetdelivery.roblox.com"));
}
