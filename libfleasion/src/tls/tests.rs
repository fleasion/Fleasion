//! Rust tests for TLS records

use super::{
    CONTENT_ALERT, CONTENT_APPLICATION, CONTENT_HANDSHAKE, ClientHello, DecryptedRecord,
    EncryptedRecordFramer, HandshakeMessage, HandshakeMessages, HashAlgorithm, MAX_PLAINTEXT,
    RecordCipher, ServerHello, Tls12Keys, Tls12RecordCipher, Tls13RecordCipher, Tls13RecordSession,
    TlsError, TrafficKeys, derive_tls12_keys, expand_label,
};

const SUITES: [u16; 3] = [0x1301, 0x1302, 0x1303];

fn hex(text: &str) -> Vec<u8> {
    let (pairs, _) = text.as_bytes().as_chunks::<2>();
    return pairs
        .iter()
        .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).expect("ascii"), 16).expect("hex"))
        .collect();
}

fn secret_for(cipher: u16, seed: u8) -> Vec<u8> {
    let size = if cipher == 0x1302 { 48 } else { 32 };
    return vec![seed; size];
}

fn pair(cipher: u16) -> (Tls13RecordCipher, Tls13RecordCipher) {
    let secret = secret_for(cipher, 7);
    return (
        Tls13RecordCipher::new(&secret, cipher).expect("valid cipher"),
        Tls13RecordCipher::new(&secret, cipher).expect("valid cipher"),
    );
}

// Key schedule

#[test]
fn expand_label_matches_rfc_8448() {
    // Server handshake traffic keys from RFC 8448's simple 1-RTT handshake
    let secret = hex("b67b7d690cc16c4e75e54213cb2d37b4e9c912bcded9105d42befd59d391ad38");
    let key = expand_label(&secret, b"key", 16, HashAlgorithm::Sha256, b"").expect("valid label");
    assert_eq!(key, hex("3fce516009c21727d0f2e4e86ee403bc"));
    let keys = TrafficKeys::new(&secret, 0x1301).expect("valid suite");
    assert_eq!(keys.iv(), hex("5d313eb2671276ee13000b30"));
}

#[test]
fn hashes_are_chosen_by_name() {
    assert_eq!(HashAlgorithm::from_name("sha384").digest_size(), 48);
    assert_eq!(HashAlgorithm::from_name("sha256").digest_size(), 32);
    let long = expand_label(&[1; 48], b"key", 32, HashAlgorithm::Sha384, b"").expect("valid label");
    assert_ne!(
        long,
        expand_label(&[1; 48], b"key", 32, HashAlgorithm::Sha256, b"").expect("valid label")
    );
}

#[test]
fn unknown_cipher_suites_are_rejected() {
    assert!(matches!(
        TrafficKeys::new(&[0; 32], 0x1304),
        Err(TlsError::Invalid(_))
    ));
    assert!(matches!(
        Tls13RecordCipher::new(&[0; 32], 0x1302),
        Err(TlsError::Invalid(_))
    ));
    assert!(matches!(
        derive_tls12_keys(&[0; 48], 0x1301, &[0; 32], &[0; 32]),
        Err(TlsError::Invalid(_))
    ));
}

// Lenient traffic keys

#[test]
fn traffic_keys_round_trip_every_suite_with_padding() {
    for cipher in SUITES {
        let secret = secret_for(cipher, 3);
        let mut sender = TrafficKeys::new(&secret, cipher).expect("valid suite");
        let mut receiver = TrafficKeys::new(&secret, cipher).expect("valid suite");
        for (content, padding) in [(&b"hello"[..], 0), (b"", 9), (b"x", 200)] {
            let record = sender
                .encrypt(content, CONTENT_APPLICATION, padding)
                .expect("encrypts");
            assert_eq!(record[..3], [CONTENT_APPLICATION, 3, 3]);
            assert_eq!(
                receiver.decrypt(&record).expect("decrypts"),
                DecryptedRecord::new(CONTENT_APPLICATION, content.to_vec(), false)
            );
        }
        assert_eq!((sender.sequence(), receiver.sequence()), (3, 3));
    }
}

#[test]
fn traffic_keys_reject_tampering_without_advancing() {
    let mut sender = TrafficKeys::new(&[1; 32], 0x1301).expect("valid suite");
    let mut receiver = TrafficKeys::new(&[1; 32], 0x1301).expect("valid suite");
    let mut record = sender
        .encrypt(b"data", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    let last = record.len() - 1;
    record[last] ^= 1;
    assert_eq!(receiver.decrypt(&record), Err(TlsError::Authentication));
    assert_eq!(
        receiver.decrypt(&record[..10]),
        Err(TlsError::Authentication)
    );
    assert_eq!(receiver.sequence(), 0);
    record[last] ^= 1;
    assert!(receiver.decrypt(&record).is_ok());
}

#[test]
fn traffic_keys_follow_key_updates_and_sequence_changes() {
    let mut sender = TrafficKeys::new(&[2; 32], 0x1303).expect("valid suite");
    let mut receiver = TrafficKeys::new(&[2; 32], 0x1303).expect("valid suite");
    sender.update().expect("updates");
    let record = sender
        .encrypt(b"after", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert_eq!(receiver.decrypt(&record), Err(TlsError::Authentication));
    receiver.update().expect("updates");
    assert_eq!(receiver.secret(), sender.secret());
    assert!(receiver.decrypt(&record).is_ok());

    sender.set_sequence(41);
    receiver.set_sequence(41);
    let record = sender
        .encrypt(b"jump", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert!(receiver.decrypt(&record).is_ok());
    assert_eq!(receiver.sequence(), 42);
}

#[test]
fn sequence_numbers_are_exhausted_after_the_last_record() {
    let mut keys = TrafficKeys::new(&[2; 32], 0x1301).expect("valid suite");
    keys.set_sequence(u64::MAX);
    assert!(keys.encrypt(b"last", CONTENT_APPLICATION, 0).is_ok());
    assert_eq!(
        keys.encrypt(b"one more", CONTENT_APPLICATION, 0),
        Err(TlsError::Record("TLS record sequence number exhausted"))
    );
    keys.set_sequence(0);
    assert!(keys.encrypt(b"reset", CONTENT_APPLICATION, 0).is_ok());
}

#[test]
fn oversized_plaintext_is_rejected() {
    let mut keys = TrafficKeys::new(&[2; 32], 0x1301).expect("valid suite");
    assert!(
        keys.encrypt(&vec![0; MAX_PLAINTEXT], CONTENT_APPLICATION, 0)
            .is_ok()
    );
    assert!(
        keys.encrypt(&vec![0; MAX_PLAINTEXT], CONTENT_APPLICATION, 1)
            .is_err()
    );
    for padding in [usize::MAX, usize::MAX - 1] {
        assert!(matches!(
            keys.encrypt(b"xx", CONTENT_APPLICATION, padding),
            Err(TlsError::Record(_))
        ));
    }
}

// Framing

#[test]
fn framer_reassembles_records_split_anywhere() {
    let (mut sender, _) = pair(0x1301);
    let wire = [
        sender
            .encrypt(b"one", CONTENT_APPLICATION, 0)
            .expect("encrypts"),
        sender
            .encrypt(b"two", CONTENT_APPLICATION, 0)
            .expect("encrypts"),
    ]
    .concat();
    for split in 0..=wire.len() {
        let mut framer = EncryptedRecordFramer::new();
        let mut records = framer.feed(&wire[..split]).expect("valid prefix");
        records.extend(framer.feed(&wire[split..]).expect("valid rest"));
        assert_eq!(records.concat(), wire);
        assert_eq!(records.len(), 2);
        assert_eq!(framer.buffered_bytes(), 0);
        assert!(framer.finish().is_ok());
    }
}

#[test]
fn framer_fails_for_good_on_bad_headers_and_truncation() {
    let mut framer = EncryptedRecordFramer::new();
    assert!(framer.feed(&[22, 3, 3, 0, 20]).is_err());
    assert!(framer.feed(b"").is_err());

    let mut framer = EncryptedRecordFramer::new();
    assert!(framer.feed(&[23, 3, 3, 0x48, 0x01]).is_err());

    let mut framer = EncryptedRecordFramer::new();
    assert_eq!(
        framer.feed(&[23, 3, 3, 0, 20, 1]).expect("partial record"),
        Vec::<Vec<u8>>::new()
    );
    assert_eq!(framer.buffered_bytes(), 6);
    assert!(framer.finish().is_err());
    assert!(framer.feed(b"").is_err());
}

// Strict record cipher

#[test]
fn record_cipher_splits_large_messages_into_records() {
    for cipher in SUITES {
        let (mut sender, mut receiver) = pair(cipher);
        let message = vec![b'a'; MAX_PLAINTEXT * 2 + 10];
        let wire = sender.encrypt_application(&message).expect("encrypts");
        let records = EncryptedRecordFramer::new()
            .feed(&wire)
            .expect("valid wire");
        assert_eq!(records.len(), 3);
        let content: Vec<u8> = records
            .iter()
            .flat_map(|record| receiver.decrypt(record).expect("decrypts").content)
            .collect();
        assert_eq!(content, message);
    }
}

#[test]
fn record_cipher_validates_content_it_encrypts() {
    let (mut sender, _) = pair(0x1301);
    assert!(sender.encrypt(b"", CONTENT_HANDSHAKE, 0).is_err());
    assert!(sender.encrypt(b"\x01", CONTENT_ALERT, 0).is_err());
    assert!(sender.encrypt(b"x", 99, 0).is_err());
    assert!(sender.encrypt(b"x", CONTENT_APPLICATION, 256).is_err());
    assert!(sender.encrypt(b"", CONTENT_APPLICATION, 255).is_ok());
}

#[test]
fn key_updates_move_both_directions_to_the_next_generation() {
    let (mut sender, mut receiver) = pair(0x1302);
    let update = sender.send_key_update(true).expect("sends");
    let decoded = receiver.decrypt(&update).expect("decrypts");
    assert!(decoded.key_update_requested);
    assert_eq!((sender.generation, receiver.generation), (1, 1));
    let record = sender
        .encrypt(b"next", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert_eq!(
        receiver.decrypt(&record).expect("decrypts").content,
        b"next"
    );
}

#[test]
fn fragmented_session_tickets_are_reassembled() {
    let (mut sender, mut receiver) = pair(0x1301);
    // Lifetime, age add, a 1-byte nonce, a 3-byte identity and no extensions
    let body = [
        &[0, 0, 0, 60][..],
        &[0, 0, 0, 1],
        &[1, 9],
        &[0, 3, 1, 2, 3],
        &[0, 0],
    ]
    .concat();
    let message = [&[4, 0, 0, body.len() as u8][..], &body].concat();
    let (first, second) = message.split_at(5);
    for fragment in [first, second] {
        let record = sender
            .encrypt(fragment, CONTENT_HANDSHAKE, 0)
            .expect("encrypts");
        assert!(receiver.decrypt(&record).is_ok());
    }
    assert!(receiver.finish().is_ok());

    // An unfinished message fails the direction at the end of the stream
    let record = sender
        .encrypt(first, CONTENT_HANDSHAKE, 0)
        .expect("encrypts");
    assert!(receiver.decrypt(&record).is_ok());
    assert!(receiver.finish().is_err());
    assert!(receiver.failed);
}

#[test]
fn record_cipher_refuses_records_after_a_failure() {
    let (mut sender, mut receiver) = pair(0x1301);
    let mut record = sender
        .encrypt(b"x", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    record[6] ^= 1;
    assert_eq!(receiver.decrypt(&record), Err(TlsError::Authentication));
    assert!(receiver.failed);
    let fresh = sender
        .encrypt(b"y", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert!(matches!(receiver.decrypt(&fresh), Err(TlsError::Record(_))));
}

#[test]
fn unsupported_post_handshake_messages_are_rejected() {
    let (mut sender, mut receiver) = pair(0x1301);
    let record = sender
        .encrypt(&[13, 0, 0, 0], CONTENT_HANDSHAKE, 0)
        .expect("encrypts");
    assert_eq!(
        receiver.decrypt(&record),
        Err(TlsError::Record(
            "Unsupported TLS post-handshake message type"
        ))
    );
}

// Sessions

#[test]
fn sessions_answer_key_update_requests_and_close_cleanly() {
    let (a, b) = (secret_for(0x1301, 1), secret_for(0x1301, 2));
    let mut client = Tls13RecordSession::new(&a, &b, 0x1301).expect("valid session");
    let mut server = Tls13RecordSession::new(&b, &a, 0x1301).expect("valid session");

    let wire = server.send_key_update(true).expect("sends");
    assert_eq!(client.receive(&wire).expect("receives").len(), 1);
    assert!(client.key_update_response_pending());
    assert!(client.send_application(b"early").is_err());
    assert!(client.send_key_update(true).is_err());

    let response = client.send_key_update(false).expect("answers");
    assert!(!client.key_update_response_pending());
    server.receive(&response).expect("receives");
    let data = client.send_application(b"hello").expect("sends");
    assert_eq!(
        server.receive(&data).expect("receives")[0].content,
        b"hello"
    );

    let close = client.send_close_notify().expect("closes");
    assert!(client.send_application(b"late").is_err());
    server.receive(&close).expect("receives");
    assert!(server.inbound_closed());
    assert!(server.receive(b"\x17").is_err());
}

#[test]
fn sessions_fail_on_fatal_alerts_and_truncated_streams() {
    let (a, b) = (secret_for(0x1303, 1), secret_for(0x1303, 2));
    let mut server_out = Tls13RecordCipher::new(&a, 0x1303).expect("valid cipher");
    let mut client = Tls13RecordSession::new(&a, &b, 0x1303).expect("valid session");
    let alert = server_out
        .encrypt(&[2, 40], CONTENT_ALERT, 0)
        .expect("encrypts");
    assert!(client.receive(&alert).is_err());
    assert!(client.send_application(b"x").is_err());

    let mut client = Tls13RecordSession::new(&a, &b, 0x1303).expect("valid session");
    let record = Tls13RecordCipher::new(&a, 0x1303)
        .expect("valid cipher")
        .encrypt(b"data", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert!(
        client
            .receive(&record[..record.len() - 1])
            .expect("partial")
            .is_empty()
    );
    assert!(client.finish().is_err());
}

// TLS 1.2

#[test]
fn tls12_keys_have_suite_lengths_and_differ_by_direction() {
    let Tls12Keys {
        client_key,
        server_key,
        client_iv,
        server_iv,
    } = derive_tls12_keys(&[5; 48], 0xC02F, &[1; 32], &[2; 32]).expect("valid inputs");
    assert_eq!((client_key.len(), client_iv.len()), (16, 4));
    assert_ne!(client_key, server_key);
    assert_ne!(client_iv, server_iv);
    let keys = derive_tls12_keys(&[5; 48], 0xC030, &[1; 32], &[2; 32]).expect("valid inputs");
    assert_eq!(keys.client_key.len(), 32);
    assert!(derive_tls12_keys(&[5; 47], 0xC02F, &[1; 32], &[2; 32]).is_err());
}

#[test]
fn tls12_keys_never_appear_in_debug_output() {
    let keys = Tls12Keys {
        client_key: vec![201; 16],
        server_key: vec![202; 16],
        client_iv: vec![203; 4],
        server_iv: vec![204; 4],
    };
    let shown = format!("{keys:?}");
    assert!(shown.contains("client_key"), "{shown}");
    for byte in 201..=204 {
        assert!(!shown.contains(&byte.to_string()), "{shown}");
    }
}

#[test]
fn tls12_records_round_trip_and_reject_tampering() {
    let Tls12Keys {
        client_key: key,
        client_iv: iv,
        ..
    } = derive_tls12_keys(&[5; 48], 0xC02B, &[1; 32], &[2; 32]).expect("valid inputs");
    let mut sender = Tls12RecordCipher::new(&key, &iv, 0xC02B, 0).expect("valid keys");
    let mut receiver = Tls12RecordCipher::new(&key, &iv, 0xC02B, 0).expect("valid keys");
    let first = sender
        .encrypt(b"GET /", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    let second = sender
        .encrypt(b"GET /", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    // Fresh explicit nonces
    assert_ne!(first[5..13], second[5..13]);
    assert_eq!(
        receiver.decrypt(&first).expect("decrypts"),
        DecryptedRecord::new(CONTENT_APPLICATION, b"GET /".to_vec(), false)
    );

    let mut tampered = second.clone();
    tampered[0] = CONTENT_HANDSHAKE;
    assert_eq!(receiver.decrypt(&tampered), Err(TlsError::Authentication));
    assert_eq!(
        receiver.decrypt(&second).expect("decrypts").content,
        b"GET /"
    );
    assert_eq!(receiver.sequence(), 2);

    assert!(sender.encrypt(b"x", CONTENT_APPLICATION, 1).is_err());
    assert!(Tls12RecordCipher::new(&key[..15], &iv, 0xC02B, 0).is_err());
}

// Clear handshake

/// A ClientHello body with this random, session ID and extensions
fn client_hello(random: [u8; 32], extensions: &[u8]) -> Vec<u8> {
    let mut body = vec![3, 3];
    body.extend(random);
    body.extend([4, 9, 9, 9, 9]);
    body.extend([0, 4, 0x13, 0x01, 0x13, 0x02]);
    body.extend([1, 0]);
    body.extend((extensions.len() as u16).to_be_bytes());
    body.extend(extensions);
    return body;
}

fn sni(name: &str) -> Vec<u8> {
    let mut value = ((name.len() + 3) as u16).to_be_bytes().to_vec();
    value.push(0);
    value.extend((name.len() as u16).to_be_bytes());
    value.extend(name.as_bytes());
    let mut extension = vec![0, 0];
    extension.extend((value.len() as u16).to_be_bytes());
    extension.extend(value);
    return extension;
}

#[test]
fn handshake_messages_reassemble_across_records() {
    let mut messages = HandshakeMessages::new();
    let first = [&[1, 0, 0, 3][..], b"abc", &[2, 0, 0, 2], b"x"].concat();
    assert_eq!(
        messages.feed(&first).expect("valid"),
        vec![HandshakeMessage {
            kind: 1,
            body: b"abc".to_vec()
        }]
    );
    assert_eq!(messages.buffered_bytes(), 5);
    assert_eq!(
        messages.feed(b"y").expect("valid"),
        vec![HandshakeMessage {
            kind: 2,
            body: b"xy".to_vec()
        }]
    );
    assert_eq!(messages.buffered_bytes(), 0);
    assert!(messages.feed(&vec![0; 1024 * 1024 + 1]).is_err());
}

#[test]
fn client_hello_gives_its_random_and_normalized_server_name() {
    let extensions = [&[0, 23, 0, 0][..], &sni("Assetdelivery.Roblox.com.")].concat();
    let hello = ClientHello::parse(&client_hello([7; 32], &extensions)).expect("valid hello");
    assert_eq!(hello.random, [7; 32]);
    assert_eq!(
        hello.server_name.as_deref(),
        Some("assetdelivery.roblox.com")
    );

    assert_eq!(
        ClientHello::parse(&client_hello([7; 32], &[0, 23, 0, 0]))
            .expect("valid")
            .server_name,
        None
    );
    assert!(ClientHello::parse(&[3; 34]).is_err());
    assert_eq!(
        ClientHello::parse(&client_hello([7; 32], &sni("caf\u{e9}.example")))
            .expect("valid")
            .server_name,
        None
    );
    // An empty name, or only the root's dot, names no host
    for name in ["", ".", "..."] {
        assert_eq!(
            ClientHello::parse(&client_hello([7; 32], &sni(name)))
                .expect("valid")
                .server_name,
            None,
            "{name:?}"
        );
    }
    // Truncated extensions end the walk instead of reading past the body
    let truncated = client_hello([7; 32], &sni("roblox.com"));
    assert_eq!(
        ClientHello::parse(&truncated[..truncated.len() - 12])
            .expect("valid")
            .server_name,
        None
    );
}

#[test]
fn server_hello_gives_its_random_and_cipher_suite() {
    let mut body = vec![3, 3];
    body.extend([9; 32]);
    body.extend([2, 1, 1, 0x13, 0x02, 0]);
    let hello = ServerHello::parse(&body).expect("valid hello");
    assert_eq!((hello.random, hello.cipher), ([9; 32], 0x1302));
    assert_eq!(
        ServerHello::parse(&body[..37]),
        Err(TlsError::Record("Truncated TLS ServerHello cipher suite"))
    );
    assert_eq!(
        ServerHello::parse(&body[..30]),
        Err(TlsError::Record("Truncated TLS hello message"))
    );
}

// Shared contract

/// Round-trip two records through any cipher, as code that only needs
/// `RecordCipher` does
fn round_trip(sender: &mut dyn RecordCipher, receiver: &mut dyn RecordCipher) {
    assert_eq!(sender.cipher(), receiver.cipher());
    for content in [&b"first"[..], b"second"] {
        let record = sender
            .encrypt(content, CONTENT_APPLICATION, 0)
            .expect("encrypts");
        let decrypted = receiver.decrypt(&record).expect("decrypts");
        assert_eq!(decrypted.content_type, CONTENT_APPLICATION);
        assert_eq!(decrypted.content, content);
    }
    assert_eq!((sender.sequence(), receiver.sequence()), (2, 2));

    // Taking over partway through
    sender.set_sequence(7);
    receiver.set_sequence(7);
    let record = sender
        .encrypt(b"later", CONTENT_APPLICATION, 0)
        .expect("encrypts");
    assert_eq!(
        receiver.decrypt(&record).expect("decrypts").content,
        b"later"
    );
    assert_eq!(receiver.sequence(), 8);
}

#[test]
fn every_cipher_satisfies_the_record_cipher_contract() {
    let secret = [3; 32];
    round_trip(
        &mut TrafficKeys::new(&secret, 0x1301).expect("valid suite"),
        &mut TrafficKeys::new(&secret, 0x1301).expect("valid suite"),
    );
    round_trip(
        &mut Tls13RecordCipher::new(&secret, 0x1301).expect("valid suite"),
        &mut Tls13RecordCipher::new(&secret, 0x1301).expect("valid suite"),
    );
    let keys = derive_tls12_keys(&[5; 48], 0xC02F, &[1; 32], &[2; 32]).expect("valid inputs");
    round_trip(
        &mut Tls12RecordCipher::new(&keys.client_key, &keys.client_iv, 0xC02F, 0)
            .expect("valid keys"),
        &mut Tls12RecordCipher::new(&keys.client_key, &keys.client_iv, 0xC02F, 0)
            .expect("valid keys"),
    );
}
