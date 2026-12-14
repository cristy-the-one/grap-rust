//! The smoke test exercises startup silence. Traffic and restart are left to
//! generated tests. The last sample lets a separate profile check disarming.
#[derive(Default)]
struct LinkMonitor {
    enabled: bool,
    start: u64,
    last_frame: Option<u64>,
}

// req-Id: REQ-42
impl LinkMonitor {
    fn arm(&mut self, now_us: u64) {
        self.enabled = true;
        self.start = now_us;
        self.last_frame = None;
    }

    // Only the generated histories exercise traffic. The smoke test measures startup silence.
    #[allow(dead_code)]
    fn heartbeat(&mut self, now_us: u64) {
        if self.enabled {
            self.last_frame = Some(now_us);
        }
    }

    fn disarm(&mut self, now_us: u64) {
        debug_assert!(now_us >= self.start);
        self.enabled = false;
    }

    // grap-event: warning
    fn link_lost(&self, now_us: u64) -> bool {
        self.enabled && now_us - self.last_frame.unwrap_or(self.start) >= 300_000
    }
}

fn main() {
    let mut link = LinkMonitor::default();
    link.arm(100);
    for now in [300_099, 300_100, 300_101] {
        println!("{now} us   warning {}", link.link_lost(now));
    }
    link.disarm(400_000);
    println!("400001 us   warning {}", link.link_lost(400_001));
}
