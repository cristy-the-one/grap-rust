//! Instrument a small controller exercise. The optional fault mode changes
//! behavior, never the recorded timestamps. Stdout is a single replay document.
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::thread;
use std::time::{Duration, Instant};

struct Stream {
    check: &'static str,
    clock: Instant,
    events: Vec<Value>,
}

impl Stream {
    fn new(check: &'static str) -> Self {
        Self {
            check,
            clock: Instant::now(),
            events: Vec::new(),
        }
    }

    fn emit(&mut self, mut event: Value) {
        event["us"] = json!(self.clock.elapsed().as_micros());
        event["seq"] = json!(self.events.len() + 1);
        self.events.push(event);
    }

    fn finish(self) -> Value {
        json!({"id": self.check, "check": self.check, "lost": 0,
               "end_us": self.clock.elapsed().as_micros(), "events": self.events})
    }
}

fn requests(fault: bool) -> Value {
    let mut trace = Stream::new("ack");
    trace.emit(json!({"event":"request","id":"A"}));
    trace.emit(json!({"event":"request","id":"B"}));
    trace.emit(json!({"event":"response","id":"B"}));
    if fault {
        thread::sleep(Duration::from_millis(55));
    }
    trace.emit(json!({"event":"response","id":"A"}));
    trace.finish()
}

fn delivery(fault: bool) -> Value {
    let mut trace = Stream::new("delivery");
    let mut queue = VecDeque::new();
    for item in ["A", "B", "A", "C"] {
        queue.push_back(item);
        trace.emit(json!({"event":"put","item":item}));
    }
    while let Some(item) = if fault {
        queue.pop_back()
    } else {
        queue.pop_front()
    } {
        trace.emit(json!({"event":"take","item":item}));
    }
    trace.finish()
}

fn timer(fault: bool) -> Value {
    let mut trace = Stream::new("timer");
    let delay = Duration::from_millis(10);
    trace.emit(json!({"event":"sleep","task":"poll","duration_us":delay.as_micros()}));
    if !fault {
        thread::sleep(delay);
    }
    trace.emit(json!({"event":"wake","task":"poll"}));
    trace.finish()
}

fn owner() -> String {
    format!("{:?}", thread::current().id())
}

fn resume(fault: bool) -> Value {
    let mut trace = Stream::new("thread");
    trace.emit(json!({"event":"bind","task":"refresh","owner":owner()}));
    trace.emit(json!({"event":"run","task":"refresh","owner":owner()}));
    trace.emit(json!({"event":"yield","task":"refresh"}));
    thread::yield_now();
    let dispatch = move || {
        trace.emit(json!({"event":"run","task":"refresh","owner":owner()}));
        trace.finish()
    };
    if fault {
        thread::spawn(dispatch).join().unwrap()
    } else {
        dispatch()
    }
}

fn slots(fault: bool) -> Value {
    let mut trace = Stream::new("slots");
    let mut free = 1;
    trace.emit(json!({"event":"open","capacity":free}));
    for task in ["first", "second", "retry"] {
        if task == "retry" {
            trace.emit(json!({"event":"release","task":"first"}));
            if !fault {
                free += 1;
            }
        }
        let ok = free > 0;
        if ok {
            free -= 1;
        }
        trace.emit(json!({"event":"acquire","task":task,"ok":ok}));
    }
    trace.finish()
}

fn main() {
    let fault = match std::env::args().nth(1).as_deref() {
        Some("--inject-faults") => true,
        None => false,
        _ => panic!("expected no argument or --inject-faults"),
    };
    let report = json!({
        "version":1, "project":"Controller lab",
        "revision":if fault {"Fault injection"} else {"Baseline"},
        "streams":[requests(fault), delivery(fault), timer(fault), resume(fault), slots(fault)]
    });
    println!("{}", serde_json::to_string_pretty(&report).unwrap());
}
