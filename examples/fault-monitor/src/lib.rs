//! Faulty baseline. A single elapsed timer cannot tell which transition is pending.

#[derive(Default)]
pub struct Monitor {
    since: u64,
    active: bool,
}

impl Monitor {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "fail" => self.since = now_us,
            "pass" => self.since = now_us,
            "qualify" => self.active |= now_us - self.since >= 5,
            "recover" => self.active &= now_us - self.since < 7,
            "inhibit" => (),
            "status" => return i32::from(self.active),
            _ => panic!("unknown event"),
        }
        0
    }
}
