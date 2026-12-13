//! Three threads move a display batch through two synchronous channels.
//! --migrate resumes rendering on the output worker, --reverse drains backwards.
//! --unlinked takes a direct channel path outside the named handoff methods.

use std::collections::{HashMap, VecDeque};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::thread;

#[derive(Default)]
struct Worker {
    engine: String,
    assignments: HashMap<String, String>,
    active: Option<String>,
}

// req-Id: UI-01
// req-Id: UI-02
// req-Id: UI-04
impl Worker {
    fn register(&mut self, task: &str, owner: &str) {
        self.engine = owner.to_owned();
        println!("{task} started {owner}");
    }

    fn bind(&mut self, task: &str, owner: &str) {
        self.assignments.insert(task.to_owned(), owner.to_owned());
    }

    fn run(&mut self, task: &str) {
        self.active = Some(task.to_owned());
        println!("{} dispatched {task}", self.engine);
    }

    fn r#yield(&mut self, task: &str) {
        assert_eq!(self.active.take().as_deref(), Some(task));
        thread::yield_now();
    }
}

#[derive(Default)]
struct Batch {
    frames: VecDeque<&'static str>,
    waiting: Option<String>,
    consumer: Option<String>,
    reverse: bool,
}

// req-Id: UI-03
// req-Id: UI-04
impl Batch {
    fn put(&mut self, task: &str, item: &'static str) {
        println!("{task} queued {item}");
        self.frames.push_back(item);
    }

    fn take(&mut self, task: &str) -> &'static str {
        self.consumer = Some(task.to_owned());
        if self.reverse {
            self.frames.pop_back()
        } else {
            self.frames.pop_front()
        }
        .unwrap()
    }

    fn sleep(&mut self, task: &str) {
        self.waiting = Some(task.to_owned());
    }

    fn wake(&mut self, task: &str) {
        assert_eq!(self.waiting.take().as_deref(), Some(task));
    }
}

type Packet = (&'static str, Batch);

struct Output(SyncSender<Packet>, Batch);

// req-Id: UI-01
// req-Id: UI-02
// req-Id: UI-03
// req-Id: UI-04
impl Output {
    fn release(self, task: &str, token: &'static str) {
        println!("{task} sent {token}");
        self.0.send((token, self.1)).unwrap();
    }
}

// req-Id: UI-01
// req-Id: UI-02
// req-Id: UI-03
// req-Id: UI-04
fn acquire(task: &str, token: &str) {
    println!("{task} accepted {token}");
}

fn receive(rx: Receiver<Packet>, task: &str) -> Batch {
    let (token, batch) = rx.recv().unwrap();
    acquire(task, token);
    batch
}

fn main() {
    let migrate = std::env::args().any(|a| a == "--migrate");
    let reverse = std::env::args().any(|a| a == "--reverse");
    let unlinked = std::env::args().any(|a| a == "--unlinked");
    let (tx, rx) = sync_channel(0);
    let (forward, inbox) = sync_channel(0);
    let mut display = Worker::default();
    display.register("startup", "display");
    display.bind("paint", "display");
    display.bind("refresh", "display");
    display.run("paint");
    display.r#yield("paint");

    let mut batch = Batch {
        reverse,
        ..Batch::default()
    };
    batch.sleep("flush");
    display.run("refresh");
    for frame in ["clock", "clock", "speed"] {
        batch.put("refresh", frame);
    }
    let bridge = thread::spawn(move || {
        let batch = receive(rx, "bridge");
        if unlinked {
            forward.send(("output-ready", batch)).unwrap();
        } else {
            Output(forward, batch).release("bridge", "output-ready");
        }
    });
    let output = thread::spawn(move || {
        let mut io = Worker::default();
        io.register("startup", "output");
        let mut batch = if unlinked {
            inbox.recv().unwrap().1
        } else {
            receive(inbox, "driver")
        };
        batch.wake("flush");
        while !batch.frames.is_empty() {
            println!("driver received {}", batch.take("driver"));
        }
        if migrate {
            io.run("paint");
        }
    });
    Output(tx, batch).release("refresh", "batch-ready");
    bridge.join().unwrap();
    output.join().unwrap();
    if !migrate {
        display.run("paint");
    }
}
