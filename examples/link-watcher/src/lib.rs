//! Link notifications. The baseline reports every miss as a fresh loss.

#[derive(Default)]
pub struct Watcher {
    last_miss: u64,
}

impl Watcher {
    pub fn step(&mut self, event: &str, now_us: u64) -> i32 {
        match event {
            "miss" => {
                self.last_miss = now_us;
                1
            }
            "good" => -i32::from(now_us - self.last_miss >= 4),
            _ => panic!("unknown event"),
        }
    }
}
