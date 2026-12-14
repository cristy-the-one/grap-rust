//! A deliberately flawed example for stateful test generation.
//! A single armed period passes the ordinary smoke test in main.

#[derive(Default)]
struct Watchdog {
    armed_at: Option<u64>,
    last_pulse: Option<u64>,
}

// req-Id: REQ-42
impl Watchdog {
    fn arm(&mut self, now_us: u64) {
        self.armed_at = Some(now_us);
    }

    fn heartbeat(&mut self, now_us: u64) {
        if self.armed_at.is_some() {
            self.last_pulse = Some(now_us);
        }
    }

    fn disarm(&mut self, now_us: u64) {
        debug_assert!(self.armed_at.is_some_and(|start| start <= now_us));
        self.armed_at = None;
    }

    // grap-event: warning
    fn indicator_on(&self, now_us: u64) -> bool {
        self.armed_at
            .is_some_and(|start| now_us - self.last_pulse.unwrap_or(start) >= 300_000)
    }
}

fn main() {
    let mut device = Watchdog::default();
    device.arm(0);
    device.heartbeat(100);
    assert!(!device.indicator_on(300_099));
    assert!(device.indicator_on(300_100));
    assert!(device.indicator_on(300_101));
    device.disarm(400_000);
}
