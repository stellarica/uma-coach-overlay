//! Background sender. Game threads only ever do a non-blocking `try_send`; every socket call
//! happens on one worker thread, and packets are dropped while the daemon is offline.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::Relaxed};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

const QUEUE: usize = 128;
const CONNECT_TIMEOUT: Duration = Duration::from_millis(150);
const IO_TIMEOUT: Duration = Duration::from_millis(1500);
/// How often to offer an undelivered roster again, so the coach may be started after the game.
const ROSTER_RETRY: Duration = Duration::from_secs(5);
const OFFLINE_BACKOFF: Duration = Duration::from_secs(2);

pub static ONLINE: AtomicBool = AtomicBool::new(false);
pub static SENT: AtomicU64 = AtomicU64::new(0);
pub static DROPPED: AtomicU64 = AtomicU64::new(0);

static SENDER: OnceLock<SyncSender<Job>> = OnceLock::new();

pub struct Job {
    pub path: &'static str,
    /// `(request id, game URL)` for `/notify/*`; `None` for JSON control calls.
    pub packet: Option<(String, String)>,
    pub body: Vec<u8>,
}

pub fn start(addr: SocketAddr) -> std::io::Result<()> {
    let (tx, rx) = sync_channel(QUEUE);
    std::thread::Builder::new()
        .name("uma-coach-forward".into())
        .spawn(move || run(addr, rx))?;
    let _ = SENDER.set(tx);
    Ok(())
}

pub fn enqueue(job: Job) {
    if !SENDER.get().is_some_and(|tx| tx.try_send(job).is_ok()) {
        DROPPED.fetch_add(1, Relaxed);
    }
}

pub fn control(path: &'static str, json: &str) {
    enqueue(Job { path, packet: None, body: json.as_bytes().to_vec() });
}

fn run(addr: SocketAddr, rx: Receiver<Job>) {
    let mut retry_at = Instant::now();
    let mut roster: Vec<Job> = Vec::new(); // the newest undelivered response of each account endpoint
    loop {
        let received = if roster.is_empty() {
            rx.recv().map_err(|_| RecvTimeoutError::Disconnected)
        } else {
            rx.recv_timeout(ROSTER_RETRY)
        };
        match received {
            Ok(job) if is_roster(&job) => keep_newest(&mut roster, job),
            // A click in the menu always tries; packets respect the backoff.
            Ok(job) if job.packet.is_some() && Instant::now() < retry_at => {
                DROPPED.fetch_add(1, Relaxed);
            }
            Ok(job) => {
                if !deliver(addr, &job) {
                    DROPPED.fetch_add(1, Relaxed);
                    retry_at = Instant::now() + OFFLINE_BACKOFF;
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return,
        }
        while !roster.is_empty() && Instant::now() >= retry_at {
            if deliver(addr, &roster[0]) {
                roster.remove(0);
            } else {
                retry_at = Instant::now() + OFFLINE_BACKOFF;
            }
        }
    }
}

fn deliver(addr: SocketAddr, job: &Job) -> bool {
    let sent = post(addr, job).is_ok();
    ONLINE.store(sent, Relaxed);
    if sent {
        SENT.fetch_add(1, Relaxed);
    }
    sent
}

fn is_roster(job: &Job) -> bool {
    job.packet.as_ref().is_some_and(|(_, url)| crate::hooks::is_account(url))
}

fn keep_newest(roster: &mut Vec<Job>, job: Job) {
    let url = |j: &Job| j.packet.as_ref().map(|(_, url)| url.clone());
    roster.retain(|old| url(old) != url(&job));
    roster.push(job);
}

/// Header values come from the game, so anything outside printable ASCII is percent-encoded.
pub fn header_value(value: &str) -> String {
    value
        .bytes()
        .map(|b| match b {
            b' '..=b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

pub fn request_head(addr: SocketAddr, job: &Job) -> String {
    let mut head = format!(
        "POST {} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\nContent-Length: {}\r\n",
        job.path,
        job.body.len()
    );
    match &job.packet {
        Some((id, url)) => {
            head += "Content-Type: application/octet-stream\r\n";
            head += &format!("X-Hachimi-Request-Id: {}\r\n", header_value(id));
            head += &format!("X-Hachimi-Game-Url: {}\r\n", header_value(url));
        }
        None => head += "Content-Type: application/json\r\n",
    }
    head + "\r\n"
}

fn post(addr: SocketAddr, job: &Job) -> std::io::Result<()> {
    let mut stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT)?;
    stream.set_write_timeout(Some(IO_TIMEOUT))?;
    stream.set_read_timeout(Some(IO_TIMEOUT))?;
    stream.write_all(request_head(addr, job).as_bytes())?;
    stream.write_all(&job.body)?;
    let mut status = [0u8; 12]; // "HTTP/1.1 200"
    stream.read_exact(&mut status)?;
    if status[9] == b'2' {
        Ok(())
    } else {
        Err(std::io::Error::other("daemon rejected the packet"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn packet_headers_cannot_be_injected() {
        let addr = "127.0.0.1:4693".parse().unwrap();
        let job = Job {
            path: "/notify/response",
            packet: Some(("ab12".into(), "https://x/single_mode\r\nEvil: 1".into())),
            body: vec![1, 2, 3],
        };
        let head = request_head(addr, &job);
        assert!(head.contains("Content-Length: 3\r\n"));
        assert!(head.contains("X-Hachimi-Game-Url: https://x/single_mode%0D%0AEvil: 1\r\n"));
        assert!(!head.contains("\r\nEvil"));
    }

    #[test]
    fn only_the_newest_roster_waits_for_the_daemon() {
        let job = |url: &str, body: u8| Job {
            path: "/notify/response",
            packet: Some(("id".into(), url.into())),
            body: vec![body],
        };
        assert!(is_roster(&job("https://h/load/index", 1)));
        assert!(!is_roster(&job("https://h/single_mode/load", 1)));
        let mut roster = Vec::new();
        for (url, body) in [("h/load/index", 1), ("h/trained_chara/load", 2), ("h/load/index", 3)] {
            keep_newest(&mut roster, job(url, body));
        }
        assert_eq!(roster.iter().map(|j| j.body[0]).collect::<Vec<_>>(), [2, 3]);
    }

    #[test]
    fn delivers_body_and_reports_offline() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let server = std::thread::spawn(move || {
            let (mut s, _) = listener.accept().unwrap();
            let mut got = Vec::new();
            let mut buf = [0u8; 1024];
            while !got.ends_with(b"BODY") {
                let n = s.read(&mut buf).unwrap();
                got.extend_from_slice(&buf[..n]);
            }
            s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").unwrap();
        });
        let job = Job { path: "/ui", packet: None, body: b"BODY".to_vec() };
        post(addr, &job).unwrap();
        server.join().unwrap();
        assert!(post(addr, &job).is_err(), "listener is gone, so this must fail, not hang");
    }
}
