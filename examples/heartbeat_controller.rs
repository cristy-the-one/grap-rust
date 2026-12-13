//! A deterministic controller exercise. No tracing calls or recorder dependency.
#[derive(Default)]
struct Controller {
    last: Option<u64>,
    strict: bool,
}

// req-Id: REQ-42
impl Controller {
    fn arm(&mut self, now_us: u64) {
        self.last = Some(now_us);
    }

    fn heartbeat(&mut self, now_us: u64) {
        if self.last.is_some() {
            self.last = Some(now_us);
        }
    }

    // grap-event: warning
    fn communication_lost(&self, now_us: u64) -> bool {
        self.last.is_some_and(|last| {
            let silence = now_us - last;
            if self.strict {
                silence > 300_000
            } else {
                silence >= 300_000
            }
        })
    }

    fn disarm(&mut self, now_us: u64) {
        debug_assert!(self.last.is_some_and(|last| now_us >= last));
        self.last = None;
    }
}

fn main() {
    let mut controller = Controller {
        strict: std::env::args().any(|arg| arg == "--fault"),
        ..Controller::default()
    };
    controller.arm(0);
    controller.heartbeat(200_000);
    for now in [499_999, 500_000, 500_001] {
        println!("{now} us   warning {}", controller.communication_lost(now));
    }
    controller.disarm(510_000);
    controller.arm(600_000);
    println!(
        "600000 us   warning {}",
        controller.communication_lost(600_000)
    );
}
